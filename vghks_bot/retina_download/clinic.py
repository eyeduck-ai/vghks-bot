"""Progressive IVI acquisition for the signed-in workspace only."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from time import monotonic

from vghks_sdk.models import NumericHistoryFilter, to_jsonable

from ..analysis_numeric import has_measurement_history, iso_day
from ..resource_gaps import GapReport, retryable
from ..retina_case import default_period
from ..settings import today
from ..tool_policy import ORDER_SCOPE
from .archive import digest, filtered, visit_key
from .collect import Patient, _case_payload, _eye_cases, _history
from .orders import (
    _row_identity,
    automatic,
    collect_orders,
    collect_soap_scans,
    default_selected,
    scan_orders,
    selection_key,
)
from .special import collect_surgery


def _day(order):
    return iso_day(order["execution_date"]) or iso_day(order["order_date"])


def _exam_priority(order):
    name = selection_key(order["name"])
    if "microsonography" in name.replace(" ", ""):
        return 0
    return 1 if default_selected(name) else 2


def _historical_key(case):
    # A new visit can renumber every link in the list. The position is not
    # part of the longitudinal encounter. Actual reads still use visit_key.
    selectors = filtered(dict(case.detail_params or {}), export=False)
    selectors.pop("index", None)
    return [case.identity[3], digest([case.identity, case.doctor_card, case.doctor_name,
                                      case.section_name, selectors])]


class ClinicPatient(Patient):
    """Finish the most recent exam before asking for older visits or bulk history."""

    extra_periods = ()
    report_target = None

    def observe_read(self, kind, key, error=None):
        if not hasattr(self, "gaps"):
            return
        token = digest(key)[:16]
        if not error:
            self.gaps.note(kind, token)
            return
        # Some older adapters signal a temporarily unavailable history by code.
        if not retryable(error) and not (kind == "history" and isinstance(error, ValueError)
                                         and str(error) == "HISTORY_UNAVAILABLE"):
            self.gaps.block(kind, token)
            return
        if kind in {"soap", "numeric", "case_orders"}:
            target = {"visit": digest(key[:5]), "date": key[3]}
        elif kind == "history":
            target = {"start": key[1] if isinstance(key, tuple) else ""}
        elif kind == "surgery_index":
            target = {"surgery": True}
        elif kind in {"detail", "report", "study", "image", "pdf"} and self.report_target:
            target = self.report_target
        else:
            return
        self.gaps.note(kind, token, target)

    def _repair(self, targets):
        # Rebuild references only from this authorized session. No saved URL
        # or stale visit link is used for a repair.
        seen, reports = set(), set()
        history = False
        for (kind, token), scope in targets.items():
            if kind == "history":
                before = len(self.issues)
                if scope.get("start"):
                    self._recent_numeric((date.fromisoformat(scope["start"]) - timedelta(days=1)).isoformat())
                else:
                    self.payload["numeric_history"] = self.read("history", "70", lambda: _history(self))
                if len(self.issues) == before:
                    self.gaps.note(kind, token)
            elif kind == "surgery_index":
                self.payload["surgery"] = collect_surgery(self, in_range=self.in_range)
            elif scope.get("visit"):
                case = next((c for c in self.cases if digest(visit_key(c)[:5]) == scope["visit"]), None)
                if case is None:
                    continue
                before = len(self.issues)
                if kind in {"soap", "numeric"}:
                    self._read_visit(case, kind)
                elif kind == "case_orders":
                    self._reports(scan_orders(self, self.visits, [case],
                                              in_range={scope["date"]}.__contains__, history=False))
                if len(self.issues) == before:
                    self.gaps.note(kind, token)
            elif scope.get("order"):
                reports.add(scope["order"])
                if scope.get("history"):
                    history = True
                else:
                    seen.add(scope["date"])
        if reports:
            rows = scan_orders(self, self.visits, self.cases, in_range=seen.__contains__, history=history)
            selected = [row for row in rows if row["id"] in reports]
            self._reports(selected)
        self.progress(status="已補查缺漏")

    def in_range(self, day):
        included = super().in_range(day)
        if included or not self.extra_periods:
            return included
        value = iso_day(day) if day else ""
        return any(start <= value <= end for start, end in self.extra_periods)

    def collect_clinic(self, mode, coverage, publish, *, today_first=False, extra_periods=()):
        self.extra_periods = extra_periods
        self.gaps = GapReport()
        self.publish = publish
        self.day = today().isoformat()
        self.visits = self.verify()
        self.cases = _eye_cases(self.visits)
        self.latest_day = next((case.identity[3] for case in self.cases
                                if case.visit_date and case.case_no and case.mrn), "")
        self.reports = {}
        self.seen_orders = {}
        self.notes = {}
        self.need_visit_numeric = True
        self.next_publish = 0
        self.first_image = True
        self.new_coverage = None
        self.progress(visits=len(self.cases))
        if mode == "repair":
            self.recent_only = self.latest_first = False
            self.gap_after, self.previous_reports = "", {}
            self.publish = None
            self._repair(self.repair_targets)
            return
        groups = defaultdict(list)
        for case in self.cases:
            groups[case.identity[3]].append(case)

        # Only a successful live run can cover a range. An imported ZIP, an
        # interrupted scan and the presence of yesterday's chart cannot.
        # Never claim coverage across a gap between a manual and an automatic range.
        start, end = next((span for span in extra_periods if span[0] <= self.day <= span[1]),
                          self.period or ("", self.day))
        keys = sorted(_historical_key(c) for c in self.cases)

        def previous(keys):
            return [item for item in keys if item[0] != self.day]

        covered = (coverage and coverage.get("schema") == 1 and coverage.get("order_scope") == ORDER_SCOPE
                   and coverage["start"] <= start
                   and coverage["end"] <= self.day and previous(coverage["cases"]) == previous(keys))
        self.recent_only = mode == "today" or bool(mode == "auto" and covered)
        self.latest_first = today_first
        # When a new appointment appears today, also check the days between
        # the previous successful intake and this appointment for delayed exams.
        self.gap_after = ""
        if covered and self.latest_day == self.day:
            last = date.fromisoformat(coverage["end"])
            if (date.fromisoformat(self.day) - last).days > 1:
                self.gap_after = coverage["end"]
        # An automatic check still asks for the latest order index. Only a
        # completed report with the same execution and references may reuse
        # its manifest. Manual refresh also checks for silently added photos.
        self.previous_reports = coverage.get("reports", {}) if covered and mode == "auto" and not today_first else {}
        if self.recent_only or today_first:
            # "today" is the existing queue command. Its target is the latest
            # verified eye visit, including work completed after that visit.
            if self.latest_day:
                self._latest(self.latest_day, groups[self.latest_day], recent=True)
            else:
                if self.cases:
                    self.issue("visits", "eyes", "NO_DATED_EYE_OUTPATIENT")
                # The patient history is available even without an eye clinic
                # visit. Bound manual checks by the request, automatic ones by
                # the last completed download.
                since = start if mode == "today" and start else default_period()["start"]
                if covered and mode == "auto" and not today_first:
                    since = coverage["end"]
                self._exams(since, (), recent=True)
        if not self.recent_only:
            days = [day for day in groups if self.in_range(day)]
            if today_first:
                # Finish the interrupted history request. Do not read the
                # priority visit, its order index or its attachments twice.
                self._surgery_titles()
                self._backfill([day for day in days if day != self.latest_day], groups, refresh_history=mode == "full")
            else:
                if mode == "auto" and self.day not in groups and self.cases and self.in_range(self.day):
                    # An earlier order may be available before today's visit
                    # appears on the outpatient list.
                    self._exams(self.day, ())
                if days:
                    self._latest(days[0], groups[days[0]])
                else:
                    self._surgery_titles()
                    self._emit(force=True)
                self._backfill(days[1:], groups, refresh_history=mode == "full")
        if not self.issues and mode != "today" and start <= self.day <= end:
            # A shorter manual retry still leaves the previously verified history intact.
            reports = {key: self.seen_orders[key] for key, row in self.reports.items()
                       if row.get("report_status") == "ready" and _day(row) >= self.latest_day}
            self.new_coverage = {"schema": 1, "order_scope": ORDER_SCOPE, "start": coverage["start"] if covered else start,
                                 "end": self.day, "cases": keys, "reports": reports}
        self.progress(status="有缺漏" if self.issues else "已讀取")

    def result(self):
        self.payload["orders"] = list(self.reports.values())
        return super().result()

    def _emit(self, *, force=False):
        # Initial clinical milestones are immediate. Batch subsequent changes
        # so a large PACS study does not rebuild the chart for every JPEG.
        if self.publish and (force or monotonic() >= self.next_publish):
            self.publish(self)
            self.next_publish = monotonic() + 1.5

    def _read_visit(self, case, kind):
        if case.identity not in self.notes:
            row = {"visit": filtered(to_jsonable(case), export=True)}
            self.notes[case.identity] = row
            self.payload["visits"].append(row)
        row = self.notes[case.identity]
        if kind in row:
            return
        day = case.identity[3]
        self.progress(status=day + (" · 取得 IVI 與 SOAP" if kind == "soap" else " · 取得視力"))
        value = self.read(kind, visit_key(case), lambda: _case_payload(self, case, kind),
                          shared=self.dedicated is not None and bool(case.visit_date))
        row[kind] = value
        if value and value["status"] == "available":
            self.progress(**{kind: self.controller.counts(self.slot)[kind] + 1})

    def _surgery_titles(self):
        # Read the index once for IVI evidence. PDFs wait until OCT and VA are visible.
        self.payload["surgery"] = collect_surgery(self, in_range=lambda _: False)
        self.progress(surgeries=len(self.payload["surgery"]["records"]))

    def _visit_numeric(self, case):
        # A single encounter can supply years of VA. Leave skipped encounters
        # untouched so a later explicit repair still reads its exact selector.
        if not self.need_visit_numeric:
            return
        self._read_visit(case, "numeric")
        report = self.notes[case.identity]["numeric"]
        # A failed request already has its own issue/repair path. Do not
        # multiply it by the number of older visits.
        self.need_visit_numeric = report is not None and not has_measurement_history(
            report, case.identity[3], self.day)

    def _recent_numeric(self, day):
        end = date.fromisoformat(self.day)
        # The single-encounter result already covers the visit. Only include
        # measurements made after it, even if the server returns older rows.
        days = min((end - date.fromisoformat(day)).days, NumericHistoryFilter().lookback_days)
        if days <= 0:
            return
        start = (end - timedelta(days=days - 1)).isoformat()
        # Never replace the all-history index with this smaller result.
        report = self.read("history", ("70", start, self.day),
                           lambda: _history(self, lookback_days=days), shared=True)
        if report and report["tables"]:
            self.payload["recent_numeric"] = {**report, "start": start, "end": self.day}

    def _latest(self, day, cases, *, recent=False):
        for case in cases:
            self._read_visit(case, "soap")
        if cases:
            self._emit(force=True)
        if not recent:
            self._surgery_titles()
        if cases:
            for case in cases:
                self._visit_numeric(case)
            if self.recent_only and (day < self.day or self.gap_after):
                self._recent_numeric(self.gap_after or day)
            self._emit(force=True)
        self._exams(day, cases, recent=recent)
        if self.reports:
            self._emit(force=True)

    def _exams(self, day, cases, *, recent=False):
        self.progress(status=f"{day} · 取得檢查影像")
        refresh = day if recent or day == self.day else ""
        if recent and self.gap_after:
            refresh = (date.fromisoformat(self.gap_after) + timedelta(days=1)).isoformat()
        # The supplement includes older orders executed since the visit.
        # Never narrow the verification proof to just the latest encounter.
        rows = scan_orders(self, self.visits, self.cases if refresh else cases,
                           in_range=lambda value: value == day, history=bool(refresh),
                           refresh_day=refresh, refresh_end=self.day if refresh else "", visit_day=day)
        self.orders.extend(rows)
        self.progress(orders=len(self.orders))
        if not refresh:
            # The same order may return again under the older prescribing
            # visit. Let the final merged index add any extra links.
            rows = [r for r in rows if r["id"] not in self.seen_orders]
        self._reports(rows, refresh_day=refresh)

    def on_attachment(self, row):
        if row["selection"] != "selected":
            return
        self.reports[row["id"]] = {**row, "report_status": "partial"}
        self._emit(force=self.first_image)
        self.first_image = False

    def _reports(self, rows, *, refresh_day=""):
        wanted = []
        unchanged = set()
        for order in rows:
            key = order["id"]
            day = _day(order)
            live = refresh_day and refresh_day <= day <= self.day
            if self.recent_only and not live:
                continue
            if not self.in_range(day) and not (live and (self.recent_only or self.latest_first)):
                if automatic(order["name"]) and key not in self.reports:
                    self.reports[key] = {**order, "selection": "history", "attachments": []}
                continue
            signature = digest([order["execution_date"], order["status"], order["_links"]])
            if self.seen_orders.get(key) == signature:
                self.reports[key]["sources"] = order["sources"]
                continue
            self.seen_orders[key] = signature
            if day < self.day and self.previous_reports.get(key) == signature:
                unchanged.add(key)
            wanted.append(order)
        wanted.sort(key=_exam_priority)
        wanted.sort(key=_day, reverse=True)
        selected = {o["name"] for o in wanted if default_selected(o["name"])}
        for row in collect_orders(self, wanted, selected, refresh_day=refresh_day, refresh_end=self.day,
                                  unchanged=unchanged):
            if (row["selection"] == "selected" and row["report_status"] in {"ready", "no_data"}
                    and not row["attachments"]):
                row["issues"].append("NO_DOWNLOADABLE_ATTACHMENT")
                self.issue("missing_attachment", row["id"], "NO_DOWNLOADABLE_ATTACHMENT")
            self.reports[row["id"]] = row

    def _backfill(self, days, groups, *, refresh_history=False):
        # Keep the independent eye index for delayed and non-visit readings.
        self.progress(status="補齊歷年視力")
        self.payload["numeric_history"] = self.read("history", "70", lambda: _history(self))
        self._emit()
        for day in days:
            for case in groups[day]:
                self._read_visit(case, "soap")
                self._visit_numeric(case)
            self._emit()
            self._exams(day, groups[day])
            self._emit()
        # Enrich once, after the visit-level pass. The two full indexes can
        # contribute extra links and historical IVI evidence, never duplicate images.
        rows = scan_orders(self, self.visits, self.cases, in_range=lambda _: False, prior=self.orders,
                           refresh_history=refresh_history)
        self.progress(orders=len(rows))
        self._reports(rows)
        operations = self.payload["surgery"]["records"]
        injection_days = {iso_day(r["surgery_date"]) for r in operations if r["category"] == "ivi_candidate"}
        candidates = {_row_identity(o) for o in rows if automatic(o["name"])}
        for index, case in enumerate(self.cases):
            day = case.identity[3]
            if self.in_range(day):
                soap = self.notes[case.identity].get("soap")
                if soap and soap["soap_structure"].get("scanned_pdf_refs"):
                    collect_soap_scans(self, case, soap)
            elif not index or day in injection_days or case.identity in candidates:
                self._read_visit(case, "soap")
            self._emit()
        if any(row.get("surgery_record_available") for row in operations):
            self.payload["surgery"] = collect_surgery(self, in_range=self.in_range)
