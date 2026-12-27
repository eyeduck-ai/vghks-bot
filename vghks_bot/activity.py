"""Search and page task families without returning the complete workbench."""
from __future__ import annotations

import json
import re
from datetime import date

CHILD_KINDS = {"history", "numeric", "registrations", "profile"}
STATUSES = {"queued", "running", "cancelling", "completed", "partial", "paused", "cancelled", "interrupted", "failed"}
SYSTEMS = {"門診系統", "審查查詢", "薪資業績", "手術系統", "進階工具", "SDK"}
LABELS = {"queued": "排隊中", "running": "執行中", "completed": "完成", "partial": "部分完成",
          "paused": "待續跑", "cancelled": "已暫停", "interrupted": "待續跑", "failed": "失敗", "cancelling": "暫停中"}


def system(task):
    kind = task.get("kind", "")
    if kind.startswith("approval_"):
        return "審查查詢"
    if kind.startswith("earnings_"):
        return "薪資業績"
    if kind == "surgery_schedule":
        return "手術系統"
    if task.get("session"):
        return "SDK"
    return "進階工具" if kind == "analysis" or task.get("cohort_id") else "門診系統"


def _mrn(value):
    # Older jobs may have received a national ID in a field intended for a chart number.
    if (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", value)
            and not re.fullmatch(r"[A-Za-z][A-Za-z0-9][0-9]{8}", value)):
        return value
    return ""


def _period(start, end):
    def day(value):
        if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            return value
        return ""

    start, end = day(start), day(end)
    if start == end:
        return start
    if start and end:
        return f"{start} ～ {end}"
    return f"{start} 起" if start else f"截至 {end}" if end else ""


def _patients(task, count, mrns):
    preview = [mrn for value in mrns if (mrn := _mrn(value))][:3]
    if count == 1 and preview:
        task["mrn"] = preview[0]
    if not count:
        return ""
    if count == 1 or not preview:
        return f"{count} 位病人"
    return f"{count} 位病人 · " + "、".join(preview) + (" 等" if count > len(preview) else "")


def _identify(task, *parts):
    # This is a projection for /activity only. Never write labels back to the
    # journal, task state, diagnostics or performance events.
    if "mrn" in task and not _mrn(task["mrn"]):
        task.pop("mrn")
        task.pop("patient_name", None)
    details = [part for part in parts if part]
    if not task.get("mrn") and re.fullmatch(r"[0-9a-f]{32}", task["id"]):
        details.append("#" + task["id"][:8])
    task["activity_label"] = " · ".join(details)


def _analysis_labels(db, runs, account, needle):
    # A journal's dates describe the launch day, not the analysis interval.
    # Use the original run's members, never the current (mutable) cohort.
    analyses = {run["id"]: run for run in runs if run.get("kind") == "analysis"}
    matches = set()
    if not analyses:
        return matches
    for row in db.execute("""
        SELECT id, json_extract(payload,'$.cohort_id') AS cohort,
               json_extract(payload,'$.options.start') AS start, json_extract(payload,'$.options.end') AS end,
               json_array_length(payload,'$.members') AS n,
               json_extract(payload,'$.members[0].mrn') AS first_mrn,
               json_extract(payload,'$.members[1].mrn') AS second_mrn,
               json_extract(payload,'$.members[2].mrn') AS third_mrn,
               CASE WHEN :q!='' THEN EXISTS(SELECT 1 FROM json_each(payload,'$.members') m
                   WHERE activity_mrn(json_extract(m.value,'$.mrn'))!='' AND
                         instr(casefold(coalesce(json_extract(m.value,'$.name'),'')||' '||
                                        json_extract(m.value,'$.mrn')), :q)>0) END AS matched
        FROM analysis_runs WHERE id IN (SELECT value FROM json_each(:ids))
        AND NOT EXISTS(SELECT 1 FROM json_each(payload,'$.members') m
            WHERE json_extract(m.value,'$.account_id') NOT IN ('', :account))
        """, {"ids": json.dumps(list(analyses)), "account": account, "q": needle}):
        run = analyses.get(row["id"])
        if not run or run.get("cohort_id") and run["cohort_id"] != row["cohort"]:
            continue
        patients = _patients(run, row["n"], (row["first_mrn"], row["second_mrn"], row["third_mrn"]))
        _identify(run, patients if not run.get("mrn") else "", _period(row["start"], row["end"]))
        if row["matched"]:
            matches.add(row["id"])
    return matches


def _task_labels(db, tasks, needle):
    # The small task headers deliberately omit identifiers, search inputs,
    # members and credentials. Project just the fields needed for display.
    detail_kinds = {"review", "eye_export", "approval_search", "approval_case", "approval_refresh", "earnings_capture"}
    ids = [task["id"] for task in tasks if task["kind"] in detail_kinds]
    details = {row["id"]: row for row in db.execute("""
        SELECT t.id, json_extract(t.payload,'$.cutoff') AS cutoff,
               CASE WHEN json_extract(t.payload,'$.refresh_mrn') IS NOT NULL AND EXISTS(
                    SELECT 1 FROM json_each(t.payload,'$.members') m
                    WHERE json_extract(m.value,'$.mrn')=json_extract(t.payload,'$.refresh_mrn'))
                    THEN json_extract(t.payload,'$.refresh_mrn') END AS refresh_mrn,
               json_extract(t.payload,'$.members[0].mrn') AS first_mrn,
               json_extract(t.payload,'$.members[1].mrn') AS second_mrn,
               json_extract(t.payload,'$.members[2].mrn') AS third_mrn,
               json_extract(t.payload,'$.filters.start_date') AS start,
               json_extract(t.payload,'$.filters.end_date') AS end,
               json_extract(t.payload,'$.filters.mrn') AS requested_mrn,
               json_extract(c.payload,'$.case.mrn') AS case_mrn,
               json_extract(t.payload,'$.reports[0].period') AS period
        FROM bot_documents t LEFT JOIN bot_documents c ON c.kind='approval_case'
            AND c.id=CASE WHEN json_extract(t.payload,'$.kind')='approval_refresh'
                          THEN CASE WHEN json_array_length(t.payload,'$.references')=1
                                    THEN json_extract(t.payload,'$.references[0]') END
                          ELSE json_extract(t.payload,'$.apply_seq') END
            AND json_extract(c.payload,'$.case.reference.apply_seq')=c.id
        WHERE t.kind='task' AND t.id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),))}
    resolved = {}
    matches = set()
    resolve_ids = [task["id"] for task in tasks if task["kind"] == "resolve"]
    if resolve_ids:
        for task_id, value in db.execute("""SELECT task_id,mrn FROM bot_task_item_summary
                WHERE task_id IN (SELECT value FROM json_each(?)) AND status='resolved' ORDER BY rowid""",
                (json.dumps(resolve_ids),)):
            if mrn := _mrn(value):
                resolved.setdefault(task_id, []).append(mrn)
                if needle and needle in mrn.casefold():
                    matches.add(task_id)
    for task in tasks:
        kind, row = task["kind"], details.get(task["id"])
        trigger = "排程" if task.get("automatic") else "手動"
        if kind in {"review", "eye_export"} and row:
            preview = row["first_mrn"], row["second_mrn"], row["third_mrn"]
            group = _patients(task, task["member_count"], preview)
            if target := _mrn(row["refresh_mrn"]):
                task["mrn"] = target
                group = f"單人更新 · 清單共 {task['member_count']} 位病人"
            _identify(task, group, _period("", row["cutoff"]))
        elif kind == "resolve":
            mrns = resolved.get(task["id"], [])
            _identify(task, f"查核 {task['identifiers_count']} 筆", _patients(task, len(mrns), mrns))
        elif kind == "approval_search" and row:
            if mrn := _mrn(row["requested_mrn"]):
                task["mrn"] = mrn
            _identify(task, _period(row["start"], row["end"]))
        elif kind in {"approval_case", "approval_refresh"}:
            if row and (mrn := _mrn(row["case_mrn"])):
                task["mrn"] = mrn
            if kind == "approval_case":
                _identify(task, f"明細 {task['parts_count']} 項")
            else:
                _identify(task, trigger, f"追蹤 {task['references_count']} 件")
        elif kind == "approval_sync":
            _identify(task, trigger, f"同步 {task['case_total']} 件" if "case_total" in task else "")
        elif kind in {"surgery_schedule", "approval_options"}:
            department = task.get("department", "")
            code = department if isinstance(department, str) and re.fullmatch("[A-Za-z0-9_-]{1,8}", department) else ""
            _identify(task, f"科別 {code}" if code else "")
        elif kind == "earnings_options":
            _identify(task, f"報表 {task['report_kinds_count']} 類")
        elif kind == "earnings_capture":
            period = row["period"] if row else None
            scope = "全部期別" if task.get("all_available") else f"報表 {task['reports_count']} 份"
            _identify(task, trigger, scope, period if task["reports_count"] == 1 and isinstance(period, str)
                      and re.fullmatch("[0-9]{5,6}", period) else "")
        else:
            _identify(task, "重新抓取" if task.get("force") else "")
    return matches


def _label_rows(db, rows, account, needle=""):
    tasks, runs = [], []
    for row in rows:
        if row.get("bot"):
            tasks.append(row)
        elif row.get("session"):
            _identify(row, "登入")
        else:
            count = row.get("counts", {}).get("patients_total")
            period = _period(row.get("start"), row.get("end")) if row.get("kind") != "analysis" else ""
            _identify(row, "重新分類" if row.get("source_id") else "", period, f"{count} 位病人" if count else "")
            runs.append(row)
    return _task_labels(db, tasks, needle), _analysis_labels(db, runs, account, needle)


def search(work, values):
    query = values.get("q", "")
    if not isinstance(query, str) or len(query) > 500:
        raise ValueError("搜尋字串最多 500 字。")
    origin, status = values.get("system", ""), values.get("status", "")
    if origin not in {"", *SYSTEMS} or status not in {"", "active", *STATUSES}:
        raise ValueError("紀錄篩選不正確。")
    start, end = values.get("start", ""), values.get("end", "")
    for value in (start, end):
        if value:
            try:
                if date.fromisoformat(value).isoformat() != value:
                    raise ValueError()
            except (TypeError, ValueError):
                raise ValueError("日期篩選不正確。") from None
    if start and end and start > end:
        raise ValueError("結束日期不可早於開始日期。")
    try:
        offset, limit = int(values.get("offset", 0)), int(values.get("limit", 40))
    except (TypeError, ValueError):
        raise ValueError("分頁不正確。") from None
    if offset < 0 or not 1 <= limit <= 200:
        raise ValueError("分頁不正確。")
    if values.get("notes", "") not in {"", "1"}:
        raise ValueError("備註篩選不正確。")
    # File journals and live state locks must be read before the SQLite batch.
    runs = [{**r, "bot": False} for r in work.history()["runs"] if r.get("kind") != "bot"
            and (not r.get("account_id") or r["account_id"] == work.account_id)]
    with work.store.library.read_snapshot() as db:
        tasks = [{**t, "bot": True} for t in work.review.db.task_summaries()
                 if not t.get("account_id") or t["account_id"] == work.account_id]
        notes = work.review.db.review_note_counts()
        sessions = [{**s, "session": True} for s in work.review.db.sdk_sessions()]
        needle = query.strip().casefold()
        db.create_function("casefold", 1, lambda text: str(text or "").casefold())
        db.create_function("activity_mrn", 1, _mrn)
        # Verify ancestry and membership even for records created by older releases.
        links = dict(db.execute("""SELECT c.task_id,p.id FROM bot_task_state c JOIN bot_documents p
            ON p.kind='task' AND p.id=json_extract(c.payload,'$.review_task_id')
            AND json_extract(p.payload,'$.kind')='review'
            WHERE json_extract(c.payload,'$.kind') IN ('history','numeric','registrations','profile')
            AND activity_mrn(json_extract(c.payload,'$.mrn'))!=''
            AND coalesce(json_extract(p.payload,'$.account_id'),'') IN ('',?)
            AND (json_extract(c.payload,'$.account_id') IS NULL OR json_extract(p.payload,'$.account_id') IS NULL
                 OR json_extract(c.payload,'$.account_id')=json_extract(p.payload,'$.account_id'))
            AND EXISTS(SELECT 1 FROM json_each(p.payload,'$.members') m
                       WHERE json_extract(m.value,'$.mrn')=json_extract(c.payload,'$.mrn'))""", (work.account_id,)))
        member_matches, analysis_matches = set(), set()
        if needle:
            member_matches, analysis_matches = _label_rows(db, tasks + runs + sessions, work.account_id, needle)
            member_matches.update(r[0] for r in db.execute("""SELECT DISTINCT t.id FROM bot_documents t,
                json_each(t.payload,'$.members') m WHERE t.kind='task' AND activity_mrn(json_extract(m.value,'$.mrn'))!='' AND
                instr(casefold(coalesce(json_extract(m.value,'$.name'),'')||' '||json_extract(m.value,'$.mrn')),?)>0""", (needle,)))
        children = {}
        for task in tasks:
            if task["id"] in links:
                children.setdefault(links[task["id"]], []).append(task)
        roots = [t for t in tasks if t["id"] not in links] + runs + sessions
        groups = []
        for task in roots:
            family = [task, *children.get(task["id"], [])] if task.get("bot") else [task]
            if origin and system(task) != origin:
                continue
            wanted = {"queued", "running", "cancelling"} if status == "active" else {status}
            if status and not any(t.get("status") in wanted for t in family):
                continue
            day = task.get("created_at", "")[:10]
            if start and day < start or end and day > end:
                continue
            if values.get("notes") and not (task.get("bot") and task.get("kind") == "review" and notes.get(task["id"], 0)):
                continue
            matches = member_matches if task.get("bot") else analysis_matches
            if needle and task["id"] not in matches and not any(needle in " ".join(str(t.get(k, "")) for k in
                    ("name", "analysis_name", "activity_label", "id", "mrn", "patient_name", "resource", "reference", "created_at")).casefold()
                    or needle in system(t).casefold() or needle in LABELS.get(t.get("status"), "").casefold() for t in family):
                continue
            latest = max(max(t.get("created_at", ""), t.get("updated_at", "")) for t in family)
            groups.append((latest, task, family))
        groups.sort(key=lambda g: (g[0], g[1]["id"]), reverse=True)
        selected = []
        for _, task, family in groups[offset:offset + limit]:
            if task.get("bot") and task.get("kind") == "review":
                parent = work.review.db.get("task", task["id"])
                task["members"] = [{"mrn": mrn, "name": m.get("name", "")}
                                   for m in parent.get("members", []) if (mrn := _mrn(m.get("mrn")))]
                task["note_count"] = notes.get(task["id"], 0)
            selected.extend(family)
        # With no text query the labels cannot affect filtering or ordering.
        # Polls only need the original membership of the current page.
        if not needle:
            _label_rows(db, selected, work.account_id)
    return {"tasks": selected, "total": len(groups), "total_groups": len(roots), "offset": offset, "limit": limit}
