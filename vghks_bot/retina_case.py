"""Pure, patient-bound projection. Calendar days and each eye are independent."""
from __future__ import annotations

import calendar
from collections import Counter, defaultdict
from datetime import date

from .analysis_numeric import EMPTY_MEASUREMENT, extract_tables, iso_day, norm
from .eye_oct import is_oct
from .retina_download.archive import digest
from .retina_download.orders import selection_key
from .retina_ivi import IVI_REVISION, extract, review_summaries
from .settings import today

EYES = ("OD", "OS")
DRUGS = {"V": "Vabysmo", "L": "Lucentis", "O": "Ozurdex", "E2": "Eylea 2 mg", "E8": "Eylea 8 mg"}
EXAMS = ("Microsonography", "Fundus Color Photo Picture, eac", "FAG")


def default_period():
    end = today()
    year, month = divmod(end.year * 12 + end.month - 1 - 18, 12)
    start = date(year, month + 1, min(end.day, calendar.monthrange(year, month + 1)[1]))
    return {"start": start.isoformat(), "end": end.isoformat()}


def exam_name(name):
    if is_oct(name):
        return EXAMS[0]
    label = selection_key(name).replace(" ", "")
    for canonical, token in zip(EXAMS[1:], ("funduscolorphotopicture", "fag"), strict=True):
        if token in label.replace("colour", "color"):
            return canonical
    return name


def _day(key):
    return {"date": key, "acuity": [], "reports": []}


def _measurements(reports, issues, *, start="", end=""):
    tables = {digest(t): t for r in reports if r for t in r.get("tables", [])}
    values = defaultdict(list)
    for row in extract_tables({"tables": list(tables.values())}, "retina"):
        for cell in row["cells"]:
            exam, value = cell["exam"].lower(), norm(cell["raw"])
            day, eye = iso_day(cell["date"]), cell["side"]
            if exam not in {"va", "vacc"} or value.casefold() in EMPTY_MEASUREMENT:
                continue
            if not day or eye not in (*EYES, "OU"):
                issues.add("部分視力未標明日期或眼別，請核對數值原表。")
                continue
            if (start and day < start) or (end and day > end):
                continue
            series = values[day, eye, exam]
            if value not in series:
                series.append(value)
    return values


def _acuity(patient, days, issues):
    """A limited recheck can correct history, but never re-date a result to its visit."""
    history = _measurements([patient.get("numeric_history")], issues)
    recent = patient.get("recent_numeric")
    if recent:
        for window in (*recent.get("earlier", ()), recent):
            history.update(_measurements([window], issues, start=window["start"], end=window["end"]))
    # Keep distinct values from individual visit reports available for review.
    visits = _measurements((v.get("numeric") for v in patient["visits"]), issues)
    unique = defaultdict(lambda: {"va": [], "vacc": []})
    for source in (history, visits):
        for (day, eye, exam), values in source.items():
            series = unique[day, eye][exam]
            series.extend(v for v in values if v not in series)
    for (day, eye), fields in sorted(unique.items()):
        if any(len(v) > 1 for v in fields.values()):
            issues.add("同日同眼有多筆不同視力，已並列原值。")
        days.setdefault(day, _day(day))["acuity"].append({
            "id": digest(["acuity", day, eye])[:24], "eye": eye,
            **{k: " ／ ".join(v) for k, v in fields.items()}})


def _reports(patient, days, issues, allowed, *, previous=None, saved=None):
    seen = set()
    old_orders = {o["id"]: o for o in previous["orders"]} if previous else {}
    old_reports = {r["id"]: r for d in saved["dates"] for r in d["reports"]} if saved else {}
    for order in patient["orders"]:
        if order.get("selection") != "selected" or order.get("report_status") == "not_executed":
            continue
        day = iso_day(order.get("execution_date", ""))
        if not day:
            issues.add("部分檢查缺少執行日，未以開立日期代替。")
            continue
        rid = digest(["report", order["id"]])[:24]
        if rid in seen:
            continue
        seen.add(rid)
        if rid in old_reports and old_orders.get(order["id"]) == order:
            # Only within a live merge, which preserves all previous files
            # and therefore the validation of this exact image sequence.
            days.setdefault(day, _day(day))["reports"].append(old_reports[rid])
            continue
        images = []
        for i, a in enumerate(order.get("attachments", [])):
            if a.get("status") != "ready":
                continue
            sha = a["sha256"]
            if (sha, a["path"], a["media_type"]) not in allowed:
                raise ValueError("醫囑附件與病人檔案清單不符。")
            images.append({"id": digest([rid, a.get("id", i), sha])[:32], "asset": sha,
                           "exam": exam_name(order["name"]),
                           "mime": a["media_type"], "eye": "", "evidence": "", "metrics": []})
        text = "\n".join(dict.fromkeys(r["text"] for r in order.get("reports", []) if r.get("text")))
        if not images:
            text = (text + "\n未取得影像或 PDF，請核對原報告。").strip()
        days.setdefault(day, _day(day))["reports"].append({
            "id": rid, "name": exam_name(order["name"]), "text": text,
            "images": images, "time": str(order.get("execution_date", ""))[10:].strip()})
    for row in days.values():
        row["reports"].sort(key=lambda r: (EXAMS.index(r["name"]) if r["name"] in EXAMS else 3, r["time"]))


def _soap_text(soap):
    """Prefer the saved full note, including prescription and procedure sections."""
    structure = soap.get("soap_structure") or {}
    for text in (soap.get("soap"), structure.get("full_text")):
        if text and text.strip():
            return text
    blocks = [block for block in structure.get("blocks") or [] if block and block.strip()]
    if blocks:
        return "\n\n".join(blocks)
    # Some historical snapshots only have structured sections.
    sections = []
    for key, label in (("subjective", "S"), ("objective", "O"), ("assessment", "A"),
                       ("plan", "P"), ("assessment_plan", "A+P")):
        if structure.get(key):
            sections.append(f"{label}\n{structure[key]}")
    for key, label in (("medications", "藥囑"), ("orders", "醫囑")):
        lines = [r.get("raw_text") or " ".join(filter(None, (r.get("name"), r.get("route"))))
                 for r in structure.get(key) or []]
        if any(lines):
            sections.append("\n".join([label, *filter(None, lines)]))
    return "\n\n".join(sections)


def clinical_records(patient, allowed=None):
    if allowed is None:
        allowed = {(x["sha256"], x["path"], x["media_type"]) for x in patient["files"]}

    def references(items):
        return [{"asset": a["sha256"], "mime": a["media_type"]} for a in items
                if (a["sha256"], a["path"], a["media_type"]) in allowed]

    notes = []
    # Match evidence by visit index before sorting. One date can have several notes.
    for index, visit in enumerate(patient["visits"]):
        soap = visit.get("soap") or {}
        text = _soap_text(soap)
        attachments = references(soap.get("attachments", []))
        if text or attachments:
            notes.append({"date": iso_day(visit["visit"].get("visit_date", "")), "soap_id": f"soap-{index}",
                          "text": text, "type": "SOAP", "attachments": attachments})
    surgeries = [{"date": iso_day(r.get("surgery_date", "")), "type": "手術紀錄",
                  "text": "\n".join(dict.fromkeys([r.get("procedure", ""), *r.get("titles", [])])),
                  "attachments": references(r.get("attachments", []))}
                 for r in (patient.get("surgery") or {}).get("records", [])]
    return {"records": sorted(notes + surgeries, key=lambda s: s["date"], reverse=True),
            "soap": max(notes, key=lambda s: s["date"], default={"date": "", "text": ""})}


def project(patient, *, events=None, previous=None, saved=None):
    days, issues = {}, set()
    allowed = {(x["sha256"], x["path"], x["media_type"]) for x in patient["files"]}
    # Live merges retain every referenced binary. An import or a parser
    # upgrade always rebuilds the corresponding sections from the source.
    reuse = bool(previous and saved and saved.get("ivi_revision") == IVI_REVISION)
    if (reuse and "_acuity_issues" in saved
            and all(previous.get(k) == patient.get(k) for k in ("numeric_history", "recent_numeric"))
            and [v.get("numeric") for v in previous["visits"] if v.get("numeric")]
            == [v.get("numeric") for v in patient["visits"] if v.get("numeric")]):
        for entry in saved["dates"]:
            if entry["acuity"]:
                days[entry["date"]] = {**entry, "reports": []}
        issues.update(saved["_acuity_issues"])
    else:
        _acuity(patient, days, issues)
    acuity_issues = sorted(issues)
    _reports(patient, days, issues, allowed, previous=previous if reuse else None,
             saved=saved if reuse else None)
    for code, n in Counter(i["code"] for i in patient.get("issues", [])).items():
        if code == "NUMERIC_PARSE_PARTIAL":
            issues.add("數值來源有解析警告，僅列可對應日期與眼別的視力原值。")
        elif code == "NO_DOWNLOADABLE_ATTACHMENT":
            issues.add(f"{n} 份檢查未提供可下載附件。")
        else:
            issues.add(f"{code} × {n}")
    if reuse and previous["visits"] == patient["visits"] and previous.get("surgery") == patient.get("surgery"):
        records = {"records": saved["records"], "soap": saved["soap"]}
    else:
        records = clinical_records(patient, allowed)
    return {"mrn": patient["mrn"], "visits": len(patient["visits"]), **records,
            "_acuity_issues": acuity_issues, "dates": [days[k] for k in sorted(days)],
            "events": extract(patient) if events is None else events, "ivi_revision": IVI_REVISION,
            "reviews": review_summaries(patient), "issues": sorted(issues)}


def all_images(data):
    for day in data["dates"]:
        for report in day["reports"]:
            yield from report["images"]


def edited_data(data, edits, predictions):
    events = {e["id"]: e for e in data["events"]}
    changes = edits.get("event", {})
    # Later SOAP may correct the source eye, changing the automatic event key.
    # Only re-associate a single saved ID with a single source on its original
    # day, even if the reviewer changed the date or excluded the injection.
    original_days = Counter(key[4:14] for key in changes if key.startswith("ivi-"))
    for eid, change in changes.items():
        if eid not in events and not eid.startswith("manual-"):
            original = eid[4:14]
            candidates = [e for e in events.values() if e["id"].startswith(f"ivi-{original}-")]
            if original_days[original] == 1 and len(candidates) == 1:
                old = events.pop(candidates[0]["id"])
                events[eid] = {**old, "id": eid}
                if old["eye"] and not eid.endswith("-unknown"):
                    events[eid]["warning"] = "來源眼別已更新，保留人工核對結果。" + old["warning"]
            else:
                warning = "保留原人工核對結果，與更新後的來源無法配對，請重新核對。"
                data["issues"].append(f"IVI {change['date']}　{warning}")
                events[eid] = {"id": eid, "sources": [], "warning": warning, "evidence": []}
        event = events.setdefault(eid, {"id": eid, "sources": ["人工新增"], "warning": ""})
        event.update(change, edited=True)
    counts = Counter((e["date"], side) for e in events.values() if not e.get("excluded")
                     for side in (EYES if e["eye"] == "OU" else [e["eye"]]))
    for event in events.values():
        event.setdefault("edited", False)
        event.setdefault("excluded", False)
        if not event["excluded"] and any(counts[event["date"], eye] > 1 for eye in (
                EYES if event["eye"] == "OU" else [event["eye"]])):
            event["warning"] = "同日同眼有多筆注射，請核對。" + event.get("warning", "")
    data["events"] = sorted(events.values(), key=lambda e: e["date"])
    apply_image_edits(all_images(data), edits.get("image", {}), predictions)
    return {**data, **default_period()}


def apply_image_edits(images, edits, predictions):
    for image in images:
        pred = predictions.get(image["asset"], {})
        for key in ("eye", "evidence", "metrics", "score", "method", "status", "features", "metrics_status"):
            if key in pred:
                image[key] = pred[key]
        image["ocr_metrics"] = image["metrics"]
        if image["id"] in edits:
            image.update(edits[image["id"]], edited=True, evidence="人工核對")
            if pred.get("eye") != image["eye"]:
                image["features"] = []
                image["metrics"] = []
            if image["eye"] in EYES:
                checked = {"CST": image.get("cst"), **image.get("sectors", {})}
                values = [{"eye": image["eye"], "value": value, "name": name, "unit": "µm",
                           "verified": True, "evidence": "人工核對"}
                          for name, value in checked.items() if value is not None]
                # A reviewed centre does not replace untouched sector readings.
                image["metrics"] = values + [m for m in image["metrics"]
                                             if checked.get(m["name"]) is None]
