"""Local glaucoma course projected from the account's verified shared resources."""
from __future__ import annotations

import hashlib
import re
from collections import Counter

from vghks_sdk import assess_data
from vghks_sdk.models import NumericTable, VisitCase
from vghks_sdk.order_status import classify_order_execution

from . import glaucoma_manual as manual
from .analysis_fetch import model, validate_patient, validate_visits
from .analysis_numeric import (
    EMPTY_MEASUREMENT,
    EYE_NUMERIC_EXAMS,
    MODULES,
    glaucoma_exam,
    iso_day,
    norm,
    numeric,
    side,
    term_match,
)
from .analysis_store import digest
from .clinical_resources import ClinicalResources
from .glaucoma_drugs import drug_options, medications
from .ophthalmic_orders import (
    eye_order_contexts,
    is_eye_visit,
    order_in_eye_context,
    patient_visits,
)
from .report_cache import current_reports, result_complete
from .review import case_key
from .settings import today
from .soap_data import display_chronic_prescriptions, scope_status


def _member(app, values):
    member = app.analysis.cohort_member(values)
    if member.get("account_id") != app.account_id:
        raise ValueError("病人不在此帳號的分析清單中。")
    return member["mrn"]


def _source(app, values):
    """Look up an existing cohort without creating a task or exposing other worklists."""
    store = app.analysis.store
    if values.get("cohort_id"):
        cohort = store.document("analysis_cohorts", values["cohort_id"])
    else:
        group = app.review.db.get("set", values.get("set_id"))
        expected = [m["mrn"] for m in group["members"]]
        cohort = next((row for row in store.documents("analysis_cohorts")
                       if row.get("source_set") == group["id"]
                       and [m["mrn"] for m in row["members"] if m.get("account_id") == app.account_id] == expected), None)
    if not cohort or not any(m.get("account_id") == app.account_id for m in cohort["members"]):
        raise ValueError("此集合沒有可檢閱的既有分析清單。")
    return {"id": cohort["id"], "source_set": cohort.get("source_set", "")}


def _visits(app, mrn):
    visits = app.review.history._visits(mrn)[0] or []
    validate_visits(visits, mrn)
    return visits


def _soap(record, mrn, case):
    if not record or record.get("id") != case_key(case):
        return False
    try:
        return ClinicalResources.cached_soap_record(record, mrn, case, allow_stale=True, allow_partial=True)
    except ValueError:
        return False


def _read_soap(app, mrn, values):
    key = values.get("visit_id")
    history = app.review.history
    case = history.case(mrn, key)
    record = app.store.library.get_record(key, include_versions=False)
    if (not is_eye_visit({"section_name": case.section_name, "section_code": case.section_code})
            or not _soap(record, mrn, case) or record["updated_at"] != values.get("updated_at")):
        raise ValueError("病歷已更新或無法核對，請重新開啟。")
    display_chronic_prescriptions(record)
    return {k: record.get(k) for k in ("id", "mrn", "date", "section", "case_no", "soap", "soap_structure")}


def _day(days, date):
    return days.setdefault(date, {"date": date, "measurements": [], "reports": [], "visits": [], "events": []})


_NOT_PROCEDURE = re.compile(
    r"\b(?:cancel(?:l?ed)?|plan(?:ned|ning)?|scheduled?|pending|deferred|aborted|no|not|non|without|"
    r"prior|previous|history|s/p|revision|post[- ]?op(?:erative)?)\b|未執行|取消|預計|預約|排程|擬行|術後|病史|曾接受",
    re.I)
_SOURCE_LINK = re.compile(r"(?i)(?:https?://|javascript:|\\\\)\S+")


def _procedure_day(value):
    # A historical mention, free-text range or planned date is not an execution date.
    if not re.fullmatch(r"(?:\d{3,4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{8})(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?", norm(value)):
        return ""
    return iso_day(value)


def project_iridotomy(row, days, issues):
    """Only verified outpatient orders are passed in. Never infer completion from a report link."""
    name, status = norm(row["name"]), norm(row.get("status", ""))
    if (not term_match(name, "Iridotomy") or _NOT_PROCEDURE.search(name) or _NOT_PROCEDURE.search(status)
            or row.get("report_status") == "not_executed"
            or not (classify_order_execution(status) == "COMPLETED"
                    or re.match(r"^(?:已執行|正式報告|completed|performed)(?:\s|\(|$)", status, re.I))):
        return
    date = _procedure_day(row.get("execution_date"))
    if not date:
        issues.add("部分 Iridotomy 醫囑缺少確切執行日，未列入時間軸。")
    elif date <= today().isoformat():
        _day(days, date)["events"].append({
            "id": digest(["iridotomy", row["id"]]), "date": date, "kind": "iridotomy", "label": "Iridotomy",
            "eye": side(name), "source": "order",
            "detail": _SOURCE_LINK.sub("[已排除來源連結]", f"{name}\n{row['execution_date']}　{status}"),
        })


def project_surgeries(index, mrn, days, issues):
    """Only PRQ operation names and their titles count. SOAP and OPPL schedules are excluded."""
    if not index:
        return
    validate_patient(index, mrn)
    if index.get("issues") or index.get("status") in {"unavailable", "partial"}:
        issues.add("手術清單未取得或不完整。")
    seen = set()
    for row in index["records"]:
        fields = [row.get("procedure", ""), *row.get("titles", [])]
        text = "\n".join(dict.fromkeys(norm(value) for value in fields if value))
        if not term_match(text, "Trabeculectomy") or _NOT_PROCEDURE.search(text):
            continue
        date = _procedure_day(row.get("surgery_date"))
        if not date:
            issues.add("部分 Trabeculectomy 手術紀錄缺少確切手術日，未列入時間軸。")
            continue
        key = digest([mrn, "trabeculectomy", date, text])
        if date > today().isoformat() or key in seen:
            continue
        seen.add(key)
        _day(days, date)["events"].append({
            "id": key, "date": date, "kind": "trabeculectomy", "label": "Trabeculectomy",
            "eye": side(text), "source": "surgery", "detail": _SOURCE_LINK.sub("[已排除來源連結]", text),
        })


def _encounters(app, mrn, visits, days):
    records = {row["id"]: row for row in app.analysis.store.records(mrn, include_updated=True)}
    drugs, seen = [], set()
    for raw in patient_visits(visits, mrn):
        if not raw.get("visit_date") or raw.get("case_type") != "O" or not is_eye_visit(raw):
            continue
        case = model(VisitCase, raw)
        key = case_key(case)
        record = records.get(key)
        if key in seen or not _soap(record, mrn, case):
            continue
        seen.add(key)
        date = case.visit_date.isoformat()
        _day(days, date)["visits"].append({
            "id": key, "case_no": case.case_no, "section": case.section_name,
            "status": scope_status(record, "medications"), "updated_at": record["updated_at"],
        })
        drugs.extend({**row, "date": date, "visit_id": key} for row in medications(record, date))
    return sorted(drugs, key=lambda row: (row["start"], row["drug"], row["eye"]))


def _numeric_sources(app, mrn):
    store = app.analysis.store
    steps = {step["key"]: step for step in store.steps(mrn, "numeric")}
    history = steps.get("numeric-history")
    if history and history["payload"].get("mrn") == mrn:
        validate_patient(history["payload"], mrn)
        yield history
    for source, _, _, saved in app.review.history.saved_eye_numeric_cases(mrn, steps):
        yield {"key": source, "mrn": mrn, "payload": saved.value, "saved_at": saved.saved_at,
               "assessment": saved.assessment}


def other_exam_warnings_only(payload):
    """Limit display warnings to this projection without changing the source's cache status."""
    flagged = [t for t in payload.get("tables", []) if t.get("parsing_issues")]
    for raw in flagged:
        title = raw.get("title")
        if title not in EYE_NUMERIC_EXAMS or title in MODULES["glaucoma"]["numeric"]:
            return False
        # Recheck the exact OD/OS grid with the SDK. JSON has converted column paths to lists.
        table = NumericTable(title, tuple(raw.get("headers", [])), tuple(raw.get("rows", [])),
                             tuple(raw.get("header_rows", [])), tuple(map(tuple, raw.get("column_paths", []))),
                             tuple(raw["parsing_issues"]))
        assessment = assess_data(table)
        if assessment.issues or not assessment.warnings or table.header_rows[0][1] != title:
            return False
    return bool(flagged)


def _measurements(app, mrn, days, issues):
    def sources():
        for step in _numeric_sources(app, mrn):
            assessment = step["assessment"]
            complete = assessment.get("complete")
            if complete is False and not assessment.get("issues") and other_exam_warnings_only(step["payload"]):
                complete = True
            yield app.analysis.store.numeric_rows(step, persist=False), complete

    project_measurements(sources(), days, issues)


def _reading(cell, raw):
    """Extract only explicit scalars. Keep the original measurement and exam designation."""
    result = {k: cell[k] for k in ("exam", "side", "unit", "raw")}
    result["value"] = None
    unit = norm(cell["unit"] or "").casefold()
    pressure = cell["exam"].startswith("IOP")
    if pressure:
        if unit and not re.fullmatch(r"mm\s*hg", unit):
            return result
        raw = re.sub(r"\s*mm\s*hg$", "", raw, flags=re.I)
    else:
        if raw.casefold().endswith(" c glasses"):
            result["correction"] = "glasses"
            raw = raw[:-len(" c glasses")]
        if unit and unit not in {"decimal", "snellen", "小數視力", "小數"}:
            return result
    fraction = not pressure and re.fullmatch(r"(20|6|3)\s*/\s*([0-9]+(?:\.[0-9]+)?)", raw)
    if fraction:
        divisor = numeric(fraction[2])
        value = int(fraction[1]) / divisor if divisor else None
    else:
        value = numeric(raw) if re.fullmatch(r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", raw) else None
    if value is not None and 0 <= value < 2**53 - 1 and (pressure or value > 0):
        result["value"] = value
    return result


def project_measurements(sources, days, issues):
    """Add cached or freshly parsed numeric rows to a glaucoma timeline."""
    # A case report can repeat the full history. Keep distinct readings, including
    # same-day rechecks, and preserve the highest multiplicity in any one source.
    seen = Counter()
    exams = set(MODULES["glaucoma"]["numeric"])
    last_day = today().isoformat()
    for rows, complete in sources:
        counts = Counter()
        if complete is False:
            issues.add("部分數值來源不完整。")
        for row in rows:
            if row["unparsed"] and exams.intersection(row["exams"]):
                issues.add("部分數值缺日期或無法解析，請核對原表。")
            for cell in row["cells"]:
                raw = norm(cell["raw"])
                date = iso_day(cell["date"])
                if cell["exam"] not in exams or raw.casefold() in EMPTY_MEASUREMENT:
                    continue
                if not date or date > last_day:
                    issues.add("部分數值缺日期或無法解析，請核對原表。" if not date else
                               "部分數值的量測日晚於今天，未列入時間軸。")
                    continue
                key = (date, cell["exam"], cell["side"], raw, cell["unit"])
                counts[key] += 1
                if counts[key] > seen[key]:
                    _day(days, date)["measurements"].append(_reading(cell, raw))
        seen |= counts


def _groups(app, mrn, visits):
    history = app.review.history
    contexts = eye_order_contexts(visits, mrn)
    sources = history._order_sources(mrn, visits=visits, categories=("*",))
    return history._groups(mrn, (row for row in sources if order_in_eye_context(row, contexts)
                            and row.get("case_type") == "O" and (glaucoma_exam(row.get("name"))
                            or term_match(row.get("name"), "Iridotomy"))), visits=visits)


def _images(store, payload, owned):
    result, seen = [], set()
    for item in payload.get("assets", []):
        sha = item.get("digest")
        if sha in seen or sha not in owned:
            continue
        try:
            _, mime = store.asset(sha)
        except ValueError:
            continue
        if mime != item.get("mime"):
            continue
        seen.add(sha)
        result.append({"digest": sha, "mime": mime})
    return result


def _reports(app, mrn, visits, issues, *, reference=None, days=None):
    groups = _groups(app, mrn, visits)
    if reference is not None:
        if not isinstance(reference, str) or reference not in groups:
            raise ValueError("醫囑不在已核對的眼科索引。")
        groups = {reference: groups[reference]}
    store, history = app.analysis.store, app.review.history
    with store.library.connect() as db:
        owned = {row[0] for row in db.execute("SELECT digest FROM analysis_asset_refs WHERE mrn=?", (mrn,))}
    steps = store.steps_for(mrn, (prefix + key for key in groups for prefix in ("history-order:", "collected-order:")))
    for order in history._public_orders(groups):
        key = order["id"]
        if not glaucoma_exam(order["name"]):
            if days is not None:
                project_iridotomy(order, days, issues)
            continue
        if classify_order_execution(order["status"]) == "NOT_EXECUTED":
            continue
        date = iso_day(order.get("execution_date"))
        if not date:
            issues.add("部分檢查缺少執行日，未列入時間軸。")
            continue
        if date > today().isoformat():
            continue
        reviewed, collected = current_reports(steps, key, groups[key])
        # A recent study can acquire new images without an order revision.
        # Prefer its newer complete manifest over an earlier review copy.
        source = steps
        if (collected and reviewed and collected["saved_at"] > reviewed["saved_at"]
                and collected["payload"].get("assets") and (collected["payload"].get("retained_assets")
                or result_complete(collected["payload"], store))):
            source = {"collected-order:" + key: collected}
        saved, _ = history._saved_report(source, key, groups[key])
        if saved and saved.get("status") == "not_executed":
            continue
        payload = saved or {}
        complete = bool(saved and result_complete(payload, store))
        if collected and collected["payload"].get("retained_assets") and not complete:
            issues.add("部分報告更新未完成，仍保留上次取得的影像。")
        images = _images(store, payload, owned)
        text = []
        for row in payload.get("texts", []):
            text.append(row.get("text") or "")
            text.extend(f"{k}　{v}" for k, v in (row.get("fields") or {}).items() if v)
        yield {"date": date, "name": order["name"], "id": key, "kind": glaucoma_exam(order["name"]).lower(),
               "time": str(order["execution_date"])[10:].lstrip(" T"), "images": images,
               "text": "\n".join(dict.fromkeys(filter(None, text))),
               "complete": complete and len(images) == len({a.get("digest") for a in payload.get("assets", [])})}


def _attachment(app, mrn, values):
    ref, sha = values.get("report_id"), values.get("id")
    if isinstance(ref, str) and isinstance(sha, str):
        for report in _reports(app, mrn, _visits(app, mrn), set(), reference=ref):
            for image in report["images"]:
                if image["digest"] == sha:
                    return image
    raise ValueError("找不到此病人的報告附件，請重新整理。")


def asset(app, params):
    if params.get("context") != app.root.context_token:
        raise ValueError("資料庫已切換。")
    with app.store.library.read_snapshot():
        image = _attachment(app, _member(app, params), params)
        path, mime = app.analysis.store.asset(image["digest"])
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != image["digest"]:
            raise ValueError("附件校驗失敗。")
    return path, mime


def preview_pdf(path):
    """Show the first page without loading a PDF viewer into every timeline cell."""
    from .retina_workbench import pdf_asset

    return pdf_asset(path, "1")[0]


def annotate(course, scope, document, can_edit):
    """Project onto a freshly read course. Never attach synthetic visits or SOAP."""
    days = {row["date"]: row for row in course["dates"]}
    drugs = course["medications"]
    for event in document.get("events", {}).values():
        row = {**event, "manual": True, "source": "manual"}
        day = _day(days, row["date"])
        if row["type"] == "medication":
            drugs.append({**row, "name": row["drug"], "start": row["date"], "days": None,
                          "chronic": False, "row_index": row["id"], "visit_id": ""})
        else:
            day["events"].append(row)
    drugs.sort(key=lambda row: (row["start"], row["drug"], row["eye"]))
    return {**course, "dates": [days[key] for key in sorted(days)], "manual_drugs": drug_options(),
            "manual_version": manual.version(scope, document), "can_edit": can_edit}


def _manual_state(app, db, cohort_id, mrn):
    # Persisting background queue progress rewrites the SQL timestamp. Only
    # changes to the logical worklist should invalidate an open editor.
    revision = db.execute("SELECT COALESCE(json_extract(payload,'$.updated_at'),"
                          "json_extract(payload,'$.created_at')) FROM analysis_cohorts WHERE id=?",
                          (cohort_id,)).fetchone()[0]
    cleared = db.execute("SELECT MAX(deleted_at) FROM clinical_cache_deletions WHERE mrn=?", (mrn,)).fetchone()[0]
    scope = (app.root.context_token, app.account_id, cohort_id, revision, mrn, cleared)
    document = app.review.db.get(manual.DOCUMENT, mrn, required=False) or {}
    if document and document.get("id") != mrn:
        raise ValueError("無法核對手動事件的病人。")
    return scope, document


def _course(app, mrn):
    visits, days, issues = _visits(app, mrn), {}, set()
    drugs = _encounters(app, mrn, visits, days)
    _measurements(app, mrn, days, issues)
    for report in _reports(app, mrn, visits, issues, days=days):
        _day(days, report["date"])["reports"].append(report)
    index = app.analysis.store.step(mrn, "surgery-index")
    if index:
        project_surgeries(index["payload"], mrn, days, issues)
    return {"mrn": mrn, "dates": [days[d] for d in sorted(days)], "medications": drugs,
            "issues": sorted(issues)}


def handle(app, action, values):
    from . import glaucoma_capture

    if action in ("extract", "verify"):
        return glaucoma_capture.handle(app, action, values)
    library = app.store.library
    with library.read_snapshot() as db:
        if action == "source":
            return _source(app, values)
        mrn = _member(app, values)
        if action == "soap":
            return _read_soap(app, mrn, values)
        if action not in ("read", "save"):
            raise ValueError("不支援的青光眼分析操作。")
        course = _course(app, mrn)
        scope, document = _manual_state(app, db, values["cohort_id"], mrn)
        editable = app.entered and not app.root.read_only
        glaucoma_capture.project(course, scope, editable, store=app.analysis.store)
        if action == "read":
            return annotate(course, scope, document, editable)

    # Keep the writer lock out of report projection. Recheck membership and
    # the edit token in the same transaction as the patient annotation.
    with app.lock, library.batch() as db:
        app._available()
        if not app.entered or app.root.read_only:
            raise ValueError("目前無法編輯手動事件。")
        _member(app, values)
        scope, document = _manual_state(app, db, values["cohort_id"], mrn)
        updated = manual.changed(scope, document, values)
        app.review.db.save(manual.DOCUMENT, updated)
        return annotate(course, scope, updated, True)
