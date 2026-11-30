"""Compare the PRQ response, SDK numeric tables and cataract projection for one patient."""

from __future__ import annotations

import argparse
import json
import re
import sys
import warnings
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from getpass import GetPassWarning, getpass
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from requests import Response
from vghks_sdk import PortalCredentials, RequestPolicy, SDKSettings, VghksSDK, assess_data
from vghks_sdk import __version__ as sdk_version
from vghks_sdk.core.connections import TLSConnectionManager
from vghks_sdk.core.errors import ParseError, error_info
from vghks_sdk.core.tls import create_requests_session
from vghks_sdk.core.transport import SafeSessionTransport
from vghks_sdk.identifiers import normalize_mrn
from vghks_sdk.models import (
    NumericHistoryFilter,
    NumericHistoryReport,
    NumericReport,
    VisitCase,
    to_jsonable,
)
from vghks_sdk.parsing import parse_numeric_history, parse_numeric_report

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from vghks_bot import __version__ as app_version  # noqa: E402
from vghks_bot.analysis_numeric import EMPTY_MEASUREMENT, MODULES, exam_name, norm  # noqa: E402
from vghks_bot.analysis_store import AnalysisStore  # noqa: E402
from vghks_bot.clinical_identity import verified_visit_cases  # noqa: E402
from vghks_bot.connection_state import require_ready  # noqa: E402
from vghks_bot.numeric_measurements import NUMBER  # noqa: E402
from vghks_bot.ophthalmic_orders import is_eye_visit  # noqa: E402
from vghks_bot.settings import credentials, timestamp, today  # noqa: E402

DEFAULT_CASE_LIMIT = 10
MAX_CASE_LIMIT = 30
REPORT_SCHEMA_VERSION = 2
NUMERIC_ENDPOINT = "/PRQWeb/QueryResNumCenter.do"
MAX_INSPECTED_CHARACTERS = 8 * 1024 * 1024
VERDICTS = {
    "INPUT_ERROR": "輸入格式不正確，請重新執行並檢查病歷號、日期及帳號。",
    "CONNECTION_FAILED": "院內登入或 PRQ 就緒檢查未完成。",
    "PROBE_FAILED": "診斷程式發生錯誤，請核對報告內的錯誤代碼。",
    "VISIT_INDEX_FAILED": "未完成就診清單核對。",
    "SDK_HISTORY_PARSE_ERROR": "SDK 歷年查詢發生解析錯誤。請比對 PRQ 頁面格式與 SDK 解析。",
    "SDK_HISTORY_QUERY_ERROR": "SDK 歷年查詢失敗。需先釐清報告內的錯誤代碼。",
    "PRQ_HISTORY_LABELS_MISSING_FROM_SDK_TABLES": "PRQ 歷年回應有眼科表格線索，SDK 表格沒有對應線索。請核對 SDK 解析與院方頁面格式。",
    "BOT_CATARACT_PROJECTION_GAP": "SDK 表格有眼科項目線索，白內障分析的數值整理沒有產出對應列。請核對專案端的項目辨識。",
    "HISTORY_QUERY_OR_RESPONSE_GAP": "單次查得到眼科資料，SDK 歷年查詢未提供對應眼科列。請比對 SDK 的歷年查詢條件與院方回應。",
    "HISTORY_DATE_OR_COVERAGE_GAP": "同一日期及檢查項目在單次可辨識，歷年未保留同樣的日期與項目。請核對歷年回應及日期解析。",
    "HISTORY_MEASUREMENT_GAP": "歷年擷取結果有同日同項目，但找不到單次查到的眼別、測量欄位或相同值。請核對院方回應及兩種格式的解析。",
    "SAMPLED_CASES_COVERED": "抽查中可辨識的單次眼科數值，均在歷年結果找到相同資料。若網頁仍缺資料，請核對專案的快取、日期篩選及呈現。",
    "CASE_COMPARISON_INCONCLUSIVE": "部分或全部單次數值無法與歷年核對。請查看比對計數，或指定一個已知有資料的就診日重試。",
}


class Measurement(NamedTuple):
    day: str
    exam: str
    eye: str
    field: str
    unit: str
    value: Decimal | str


def measurement_value(value):
    text = norm(value).casefold().replace("−", "-")
    if text in EMPTY_MEASUREMENT:
        return None
    return Decimal(text) if re.fullmatch(NUMBER, text) else text


def scalar_field(cell, unit):
    label = norm(cell["metric"]).casefold()
    label = re.sub(r"(?<![a-z0-9])" + re.escape(cell["exam"].casefold()) + r"(?![a-z0-9])", "", label)
    label = re.sub(r"\b(?:od|os|ou)\b|[右左雙]眼", "", label)
    if unit:
        label = label.replace(f"({unit})", "").replace(f"[{unit}]", "")
    label = norm(re.sub(r"\(\s*\)|\[\s*\]", "", label)).strip(" /:：-_")
    return "" if label in {"value", "result", "measurement", "數值", "測量值", "結果", "讀數"} else label


def report_measurements(rows):
    """Keep distinct comparable observations in memory only."""
    observed, unresolved = set(), 0
    for row in rows:
        if not row["cells"]:
            unresolved += 1
        for cell in row["cells"]:
            if cell["parsed"]["kind"] != "scalar":
                continue
            value = measurement_value(cell["raw"])
            if value is None:
                continue
            if not cell["date"]:
                unresolved += 1
                continue
            unit = norm(cell["unit"]).casefold()
            observed.add(Measurement(cell["date"], cell["exam"], cell["side"], scalar_field(cell, unit), unit, value))
        for measure in row["measurements"]:
            if measure["kind"] == "scalar":
                continue
            if not any(measurement_value(raw) is not None for raw in measure["raw"]):
                continue
            fields = {field: value for field, value in measure["exact"].items()
                      if value is not None and field not in {"se", "kavg"}}
            if not measure["date"] or not fields:
                unresolved += 1
                continue
            # The parser assigns semantic fields to packed and split values.
            # Its group-level unit belongs only to the first source column.
            for field, value in fields.items():
                observed.add(Measurement(measure["date"], measure["exam"], measure["side"], field, "", Decimal(value)))
    return observed, unresolved


def measurement_status(item, history_rows, has_history_pair):
    if not history_rows:
        return "context_unresolved" if has_history_pair else "missing_date_or_exam"
    same_eye = [row for row in history_rows if row.eye == item.eye]
    if not same_eye:
        return "missing_eye" if item.eye and all(row.eye for row in history_rows) else "context_unresolved"
    same_field = [row for row in same_eye if row.field == item.field]
    if not same_field:
        return "missing_field" if item.field and all(row.field for row in same_eye) else "context_unresolved"
    units = [row for row in same_field if row.unit == item.unit]
    if not units:
        return "context_unresolved"
    return "matched" if item in units else "value_not_found"


def measurement_counts(case_measurements, history_index, history_pairs):
    counts = dict.fromkeys(("matched", "missing_date_or_exam", "missing_eye", "missing_field",
                            "value_not_found", "context_unresolved"), 0)
    for item in case_measurements:
        pair = (item.day, item.exam)
        counts[measurement_status(item, history_index.get(pair, ()), pair in history_pairs)] += 1
    return {"case_measurements": len(case_measurements), **counts}


def label_count(parts):
    return len({exam_name(part) for part in parts} - {""})


def html_shape(html):
    """Inspect static structure only and retain counts without storing the response."""
    if len(html) > MAX_INSPECTED_CHARACTERS:
        return {"status": "size_limit"}
    soup = BeautifulSoup(html, "html.parser")
    tables = soup.find_all("table")
    eye_tables = 0
    for table in tables:
        rows = [row for row in table.find_all("tr") if row.find_parent("table") is table]
        headings = [tag.get_text(" ", strip=True) for tag in table.find_all(["caption", "th"])
                    if tag.find_parent("table") is table]
        title = table.find(class_="mTitle")
        if title and title.find_parent("table") is table:
            headings.append(title.get_text(" ", strip=True))
        cells = [row.find_all("td", recursive=False) for row in rows]
        data = [[cell.get_text(" ", strip=True) for cell in row] for row in cells if row]
        eye_tables += any(any(row) for row in data) and bool(label_count([*headings, *(row[0] for row in data)]))
    scripts = [tag.string or tag.get_text() for tag in soup.find_all("script")]
    writes = [source for source in scripts if "document.write" in source]
    return {"status": "observed", "data_container": soup.find(id="data") is not None,
            "static_tables": len(tables), "static_eye_labeled_tables_with_rows": eye_tables,
            "document_write_scripts": len(writes),
            "document_write_scripts_with_eye_label_hints": sum(bool(label_count((source,))) for source in writes)}


class NumericTransport(SafeSessionTransport):
    """Look at the same decoded text that the SDK hands to its numeric parser."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.observation = {"status": "unobserved"}
        self.last_response = None

    def reset_observation(self):
        self.observation = {"status": "unobserved"}
        self.last_response = None

    def text(self, response):
        html = super().text(response)
        path = urlsplit(response.url or "")
        if path.path == NUMERIC_ENDPOINT and response is not self.last_response:
            if parse_qs(path.query).get("queryType") in (["case"], ["condition"]):
                self.last_response = response
                try:
                    self.observation = html_shape(html)
                except Exception:
                    self.observation = {"status": "inspection_error"}
        return html


def probe_sdk(portal_credentials):
    settings = SDKSettings(request_policy=RequestPolicy())
    session, _ = create_requests_session(ca_bundle=settings.ca_bundle)
    connections = TLSConnectionManager(settings)
    connections.apply_all(session)
    transport = NumericTransport(policy=settings.request_policy, verify=settings.requests_verify,
                                 session=session, connections=connections)
    sdk = VghksSDK(settings=settings, credentials=portal_credentials, transport=transport)
    return sdk, transport


def report_summary(report, name):
    assessment = assess_data(report)
    eye_labeled_rows = 0
    for table in report.tables:
        known = label_count((table.title, *table.headers, *(part for path in table.column_paths for part in path)))
        eye_labeled_rows += sum(bool(known or label_count(row)) for row in table.rows)
    structure = AnalysisStore._numeric_structure(name, to_jsonable(report), "")
    cataract_exams = set(MODULES["cataract"]["numeric"])
    rows = [row for row in structure["rows"] if cataract_exams.intersection(row["exams"])]
    dated_items = {(row["date"], exam) for row in rows if row["date"]
                   for exam in cataract_exams.intersection(row["exams"])}
    measurements, unresolved = report_measurements(rows)
    return ({"status": "ok", "sdk_tables": len(report.tables), "sdk_rows": assessment.item_count,
             "sdk_eye_labeled_rows": eye_labeled_rows, "sdk_availability": assessment.availability,
             "sdk_complete": assessment.complete,
             "sdk_issue_codes": sorted({issue.code for issue in (*assessment.issues, *assessment.warnings)}),
             "bot_cataract_rows": len(rows), "bot_cataract_rows_with_cells": sum(bool(row["cells"]) for row in rows),
             "bot_cataract_unparsed_rows": sum(row["unparsed"] for row in rows),
             "bot_cataract_dated_item_pairs": len(dated_items),
             "bot_cataract_comparable_measurements": len(measurements),
             "bot_cataract_unresolved_rows_or_measurements": unresolved}, dated_items, measurements)


def error_summary(exc):
    info = error_info(exc)
    return {"status": "error", "code": info.code, "category": info.category,
            "root_code": info.root_cause.code, "http_status": info.http_status}


def collect_query(transport, key, query, check):
    transport.reset_observation()
    try:
        report = query()
        if not check(report):
            raise ParseError("report context mismatch", code="PROBE_REPORT_CONTEXT_MISMATCH")
    except Exception as exc:
        summary, dates, measurements = error_summary(exc), set(), set()
    else:
        try:
            summary, dates, measurements = report_summary(report, key)
        except Exception as exc:
            # Distinguish an application projection crash from a failed SDK call.
            summary, dates, measurements = {"status": "projection_error", "error": error_summary(exc)}, set(), set()
    summary["prq_response"] = transport.observation
    transport.reset_observation()
    return summary, dates, measurements


def compare(history, cases, case_items, history_items, comparison):
    if history["status"] == "error":
        return "SDK_HISTORY_PARSE_ERROR" if history["category"] == "PARSE" else "SDK_HISTORY_QUERY_ERROR"
    reports = [history, *cases]
    if ((history["prq_response"].get("static_eye_labeled_tables_with_rows", 0) and not history.get("sdk_eye_labeled_rows"))
            and history["status"] == "ok"):
        return "PRQ_HISTORY_LABELS_MISSING_FROM_SDK_TABLES"
    if any(report["status"] == "projection_error" or
           (report.get("sdk_eye_labeled_rows") and not report.get("bot_cataract_rows")) for report in reports):
        return "BOT_CATARACT_PROJECTION_GAP"
    if not case_items:
        return "CASE_COMPARISON_INCONCLUSIVE"
    if not history.get("sdk_eye_labeled_rows"):
        return "HISTORY_QUERY_OR_RESPONSE_GAP"
    if case_items - history_items:
        return "HISTORY_DATE_OR_COVERAGE_GAP"
    if any(comparison[key] for key in ("missing_eye", "missing_field", "value_not_found")):
        return "HISTORY_MEASUREMENT_GAP"
    if (not comparison["case_measurements"] or comparison["context_unresolved"]
            or any(report["status"] != "ok" or report["sdk_complete"] is not True
                   or report["bot_cataract_unresolved_rows_or_measurements"] for report in reports)):
        return "CASE_COMPARISON_INCONCLUSIVE"
    return "SAMPLED_CASES_COVERED"


def probe(sdk, transport, mrn, visit_day, limit, progress=lambda _: None):
    history_filter = NumericHistoryFilter()
    current_day = today()
    result = {"history_lookback_days": history_filter.lookback_days, "case_limit": limit, "cases": []}
    try:
        progress("檢查院內登入及 PRQ 連線…")
        require_ready(sdk.auth.check(only=("prq",)))
    except Exception as exc:
        return {**result, "connection": error_summary(exc), "verdict": "CONNECTION_FAILED"}
    try:
        progress("核對病人就診清單…")
        visits = verified_visit_cases(sdk, mrn)
    except Exception as exc:
        return {**result, "visits": error_summary(exc), "verdict": "VISIT_INDEX_FAILED"}
    selected = {case.identity: case for case in visits if case.case_type == "O" and case.visit_date
                and case.visit_date <= current_day and is_eye_visit(to_jsonable(case))
                and (visit_day is None or case.visit_date == visit_day)}
    cases = sorted(selected.values(), key=lambda case: case.visit_date, reverse=True)[:limit]
    result["visits"] = {"status": "ok", "total": len(visits), "eligible_eye_outpatient": len(selected),
                        "sampled": len(cases), "date_filter_used": visit_day is not None}
    progress("讀取 SDK 歷年數值報告…")
    history, history_items, history_measurements = collect_query(transport, "numeric-history",
        lambda: sdk.records.get_numeric_history(mrn, history_filter),
        lambda report: isinstance(report, NumericHistoryReport) and report.mrn == mrn)
    result["history"] = history
    history_index = defaultdict(list)
    for measurement in history_measurements:
        history_index[(measurement.day, measurement.exam)].append(measurement)
    case_items, case_measurements = set(), set()
    cutoff = (current_day - timedelta(days=history_filter.lookback_days)).isoformat()
    for index, case in enumerate(cases, 1):
        progress(f"讀取第 {index}/{len(cases)} 筆眼科門診單次報告…")
        report, items, measurements = collect_query(transport, "numeric-case",
            lambda case=case: sdk.records.get_numeric_report(case),
            lambda report, case=case: isinstance(report, NumericReport) and report.case.identity == case.identity
            and report.case.patient_mrn == mrn)
        eligible = {item for item in items if item[0] >= cutoff}
        eligible_measurements = {item for item in measurements if item.day >= cutoff}
        case_items.update(eligible)
        case_measurements.update(eligible_measurements)
        result["cases"].append({"sample": index, "in_history_window_pairs": len(eligible),
            "same_date_and_item_in_history_pairs": len(eligible & history_items) if history["status"] == "ok" else None,
            "measurement_comparison": measurement_counts(eligible_measurements, history_index, history_items)
            if history["status"] == "ok" else None,
            **report})
    result["same_date_and_item_missing_from_history_pairs"] = (
        len(case_items - history_items) if history["status"] == "ok" else None)
    comparison = measurement_counts(case_measurements, history_index, history_items) if history["status"] == "ok" else None
    result["measurement_comparison"] = comparison
    result["verdict"] = compare(history, result["cases"], case_items, history_items, comparison)
    return result


def self_test():
    day = today() - timedelta(days=2)
    mrn, case_number = "SYNTHETIC-MRN", "SYNTHETIC-VISIT"
    case = VisitCase(mrn, day, "O", case_number, "70", "眼科")
    sample = (f'<div id="data"><table class="eTable"><caption>Va</caption>'
              f'<tr><th>日期</th><th>OD</th></tr><tr><td>{day}</td><td>987.654321</td></tr></table></div>')
    empty = '<div id="data"></div>'
    other_day = day - timedelta(days=1)
    unclassified = sample.replace("<caption>Va</caption>", "").replace("<th>日期</th>", "<th>測試欄位</th>").replace(str(day), "Va")
    transport = NumericTransport(policy=RequestPolicy())

    def parsed(html, parser, query):
        response = Response()
        response.url = f"https://synthetic.invalid{NUMERIC_ENDPOINT}?queryType={query}"
        response._content = html.encode("utf-8")
        return parser(transport.text(response))

    sdk = SimpleNamespace(auth=SimpleNamespace(check=lambda only: SimpleNamespace(ok=True)), records=SimpleNamespace(
        get_visit_cases=lambda _: [case],
        get_numeric_report=lambda _: parsed(sample, lambda text: parse_numeric_report(text, case), "case")))
    sdk_instance, sdk_transport = probe_sdk(PortalCredentials("synthetic-account", "synthetic-password"))
    with sdk_instance:
        checks = {"BUNDLED_SDK_INITIALIZATION": sdk_instance.connection_status() == sdk_transport.connections.snapshot()}
    for key, response in (("HISTORY_QUERY_OR_RESPONSE_GAP", empty),
                          ("PRQ_HISTORY_LABELS_MISSING_FROM_SDK_TABLES", sample.replace('class="eTable"', "")),
                          ("BOT_CATARACT_PROJECTION_GAP", unclassified),
                          ("HISTORY_DATE_OR_COVERAGE_GAP", sample.replace(str(day), str(other_day))),
                          ("SAMPLED_CASES_COVERED", sample)):
        sdk.records.get_numeric_history = lambda _, _filter, response=response: parsed(
            response, lambda text: parse_numeric_history(text, mrn=mrn), "condition")
        result = probe(sdk, transport, mrn, None, DEFAULT_CASE_LIMIT)
        rendered = json.dumps(result)
        checks[key] = result["verdict"] == key and all(value not in rendered for value in
            (mrn, case_number, day.isoformat(), other_day.isoformat(), "987.654321", "<table"))

    def table(exam, headers, values):
        columns = "".join(f"<th>{value}</th>" for value in ("日期", *headers))
        cells = "".join(f"<td>{value}</td>" for value in (day.isoformat(), *values))
        return (f'<div id="data"><table class="eTable"><caption>{exam}</caption>'
                f"<tr>{columns}</tr><tr>{cells}</tr></table></div>")

    eyes = table("Va", ("OD", "OS"), ("987.654321", "HM"))
    refraction = table("驗光-散瞳前", ("OD",), ("-1.25 -0.50 X 160",))
    split = table("驗光-散瞳前", ("OD SPH (D)", "OD CYL (D)", "OD Axis (°)"), ("-1.250", "−0.500", "160"))
    no_axis = table("驗光-散瞳前", ("OD SPH (D)", "OD CYL (D)"), ("-1.25", "-0.50"))
    for check, single, historical, verdict, count_key, count in (
        ("SAME_ITEM_MISSING_EYE", eyes, table("Va", ("OD", "OS"), ("987.654321", "--")),
         "HISTORY_MEASUREMENT_GAP", "missing_eye", 1),
        ("SAME_EYE_VALUE_NOT_FOUND", eyes, table("Va", ("OD", "OS"), ("123.456789", "HM")),
         "HISTORY_MEASUREMENT_GAP", "value_not_found", 1),
        ("FORMAT_AND_TEXT_MATCH", eyes, table("Va", ("右眼", "左眼"), ("＋９８７.６５４３２１０", "hm")),
         "SAMPLED_CASES_COVERED", "matched", 2),
        ("MISSING_EYE_CONTEXT", sample, table("Va", ("數值",), ("987.654321",)),
         "CASE_COMPARISON_INCONCLUSIVE", "context_unresolved", 1),
        ("COMPOUND_FORMAT_MATCH", refraction, split, "SAMPLED_CASES_COVERED", "matched", 3),
        ("SAME_EYE_MISSING_FIELD", refraction, no_axis, "HISTORY_MEASUREMENT_GAP", "missing_field", 1),
    ):
        sdk.records.get_numeric_report = lambda _, html=single: parsed(
            html, lambda text: parse_numeric_report(text, case), "case")
        sdk.records.get_numeric_history = lambda _, _filter, html=historical: parsed(
            html, lambda text: parse_numeric_history(text, mrn=mrn), "condition")
        result = probe(sdk, transport, mrn, day, DEFAULT_CASE_LIMIT)
        rendered = json.dumps(result)
        counts = result["measurement_comparison"]
        checks[check] = (result["verdict"] == verdict and result["same_date_and_item_missing_from_history_pairs"] == 0
                         and counts[count_key] == count and result["cases"][0]["measurement_comparison"] == counts
                         and all(value not in rendered for value in
                                 (mrn, case_number, day.isoformat(), "987.654321", "123.456789", "-1.25", "<table")))
    transport.close()
    return {"ok": all(checks.values()), "self_test_checks": checks}


def sdk_commit():
    try:
        metadata = json.loads(distribution("vghks-sdk").read_text("direct_url.json") or "{}")
        return metadata.get("vcs_info", {}).get("commit_id", "unknown")
    except (PackageNotFoundError, ValueError):
        return "unknown"


def main():
    parser = argparse.ArgumentParser(description="VGHKS 眼科數值診斷")
    parser.add_argument("--visit-date", type=date.fromisoformat, help="只查指定就診日 YYYY-MM-DD")
    parser.add_argument("--max-cases", type=int, default=DEFAULT_CASE_LIMIT, metavar=f"1-{MAX_CASE_LIMIT}")
    parser.add_argument("--output", type=Path, help="指定新報告的位置")
    parser.add_argument("--self-test", action="store_true", help="使用合成資料執行離線自測")
    args = parser.parse_args()
    if not 1 <= args.max_cases <= MAX_CASE_LIMIT:
        parser.error(f"--max-cases 需介於 1 和 {MAX_CASE_LIMIT}。")
    stamp = timestamp()[:26].replace(":", "")
    output = args.output or Path.cwd() / f"VGHKS-Ophthalmic-Numeric-{stamp}.json"
    if args.self_test:
        result = self_test()
    else:
        print(f"VGHKS 眼科數值診斷 v{REPORT_SCHEMA_VERSION}\n請在院內授權環境執行。"
              "報告只保留查詢結果統計與錯誤代碼。", flush=True)
        try:
            mrn = normalize_mrn(input("病歷號：").strip())
            day = args.visit_date
            if day is None:
                selected = input("已知有單次數值的就診日 YYYY-MM-DD（Enter 跳過）：").strip()
                day = date.fromisoformat(selected) if selected else None
            username = input("院內 Portal 帳號：")
            with warnings.catch_warnings():
                warnings.simplefilter("error", GetPassWarning)
                username, password = credentials(username, getpass("院內 Portal 密碼（輸入不顯示）："))
            credentials_value = PortalCredentials(username, password).validate()
            del password
        except (EOFError, KeyboardInterrupt):
            return 130
        except Exception as exc:
            result = {"verdict": "INPUT_ERROR", "input": error_summary(exc)}
        else:
            try:
                sdk, transport = probe_sdk(credentials_value)
                with sdk:
                    result = probe(sdk, transport, mrn, day, args.max_cases, lambda message: print(message, flush=True))
            except KeyboardInterrupt:
                return 130
            except Exception as exc:
                result = {"verdict": "PROBE_FAILED", "error": error_summary(exc)}
    result.update(schema_version=REPORT_SCHEMA_VERSION, vghks_bot_version=app_version,
                  sdk_version=sdk_version, sdk_commit=sdk_commit())
    try:
        with output.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    except OSError:
        print("無法寫入報告。請指定可寫入且尚未存在的檔案。", file=sys.stderr)
        return 1
    if args.self_test:
        return 0 if result["ok"] else 1
    print(f"\n{VERDICTS[result['verdict']]}\n報告位置：{output.resolve()}", flush=True)
    try:
        input("按 Enter 結束。")
    except (EOFError, KeyboardInterrupt):
        pass
    return 2 if result["verdict"] in {"INPUT_ERROR", "CONNECTION_FAILED", "VISIT_INDEX_FAILED", "PROBE_FAILED"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
