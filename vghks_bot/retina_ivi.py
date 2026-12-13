"""Offline IVI candidates. Evidence of billing or authorization is not a drug confirmation."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from vghks_sdk.models.review import REVIEW_DECISIONS

from .retina_download.archive import digest, encoded

IVI_REVISION = 8

_EYES = {"右眼": "OD", "左眼": "OS", "雙眼": "OU", "兩眼": "OU"}
_APPLICATION_EYES = {"IVR": "OD", "IVL": "OS"}
_SIDE = r"(?<![A-Z])O[DSU](?![A-Z])|右眼|左眼|雙眼|兩眼"
_WHEN = r"(?:19|20)\d\d[-/.]?\d\d[-/.]?\d\d(?!\d)"
_DRUGS = {"V": ("VABYSMO", "FARICIMAB"), "L": ("LUCENTIS", "RANIBIZUMAB"), "O": ("OZURDEX",)}
_CODE = r"E[28]|[VLO]"
_PROCEDURE = re.compile(
    rf"(?<![A-Z])IVI(?:{_CODE})?(?![A-Z])|INTRA[ -]*VIT(?:REOUS|REAL)\s*INJ"
    r"|玻璃體腔?內?(?:藥物)?(?:注射|植入)"
)
_PLAN = re.compile(
    r"\b(?:PLAN(?:NED)?|SCHEDULED?|WILL|MAY|CONSIDER|SUGGEST|REFUSE[DS]?|CANCEL\w*)\b"
    r"|\b(?:NO|NOT)\s*(?:IVI|INTRAVIT|PERFORMED|GIVEN|DONE|$)"
    r"|預計|預約|考慮|建議|取消|拒絕|未施打|未執行"
)
# A compact drug suffix (IVIV) and a separated one (IVI-V) carry the same code.
# Keep the original spelling in the excerpt for review.
_HEAD = re.compile(
    rf"(?<![A-Z])IVI\s*[-–—]?\s*(?P<drug>{_CODE}|E)?(?![A-Z])"
    rf"\s*(?P<before>\([^()\n]{{1,60}}\))?\s*(?P<eye>{_SIDE})?"
    r"\s*(?P<after>\([^()\n]{1,60}\))?\s*[:：]?\s*"
)
_DATES = re.compile(rf"(?P<date>{_WHEN})\s*(?P<note>\([^()\n]{{1,60}}\))?\s*[,、;]?\s*")
_RANK = {"SOAP": 0, "藥囑": 1, "手術紀錄": 2}
_TABLE = re.compile(
    r"^\s*[\[【]?\s*(?:藥\s*名|藥品名稱|藥囑|用藥清單|處方藥|慢性病連續處方箋|檢查驗項目|計價醫囑"
    r"|MEDICATIONS?\b|PRESCRIPTIONS?\b|ORDERS?\s*:|RX\s*:)"
)
_SECTION = re.compile(r"^\s*(?:[SOAP]|A[+/]P|SUBJECTIVE|OBJECTIVE|ASSESSMENT|PLAN)\s*:")


def _norm(text):
    return unicodedata.normalize("NFKC", str(text or "")).upper().replace("_", " ")


def _date(value):
    match = re.match(_WHEN, _norm(value).strip())
    if match:
        try:
            return date.fromisoformat(re.sub(r"\D", "", match[0])).isoformat()
        except ValueError:
            pass
    return ""


def _only(values):
    choices = set(filter(None, values))
    return choices.pop() if len(choices) == 1 else ""


def _eye(text):
    return _only(_EYES.get(side, side) for side in re.findall(_SIDE, _norm(text)))


def _drug(text):
    normalized = _norm(text)
    compact = re.sub(r"[\s-]+", "", normalized)
    result = {k for k, names in _DRUGS.items() if any(n in compact for n in names)}
    if "EYLEA" in compact or "AFLIBERCEPT" in compact:
        if re.search(r"(?<![.\d])8(?:\.0+)?MG", compact):
            result.add("E8")
        if re.search(r"(?<![.\d])(?:2|40)(?:\.0+)?MG", compact):
            result.add("E2")
    result.update(re.findall(rf"(?<![A-Z])IVI\s*[-–—]?\s*({_CODE})(?![A-Z])", normalized))
    return _only(result)


def _bill(note):
    text = re.sub(r"[()\s,]", "", note or "")
    if re.fullmatch(_CODE, text):
        return text
    if "VET" in text or "榮民" in text:
        return "vet"
    if re.search(r"(?<!\d)(?:3K|3000)(?!\d)", text):
        return "3K"
    return ""


@dataclass(frozen=True)
class _Evidence:
    source: str
    recorded: str
    eye: str
    drug: str = ""
    billing: str = ""
    text: str = ""
    soap_id: str = ""
    application_eye: str = ""


def _history(text, observed, soap_id=""):
    """A date must follow the IVI header. A visit date preceding a history is not an injection."""
    in_table = False
    for original in unicodedata.normalize("NFKC", text).splitlines():
        line = _norm(original)
        if _TABLE.match(line):
            in_table = True
        if _SECTION.match(line):
            in_table = False
        if in_table or "IVI" not in line:
            continue
        # Repeated injection histories usually contain no plan wording.
        # Scanning each progressively longer prefix would be quadratic.
        may_be_planned = _PLAN.search(line)
        for head in _HEAD.finditer(line):
            if may_be_planned:
                context = re.split(r"[;。]|S\s*/\s*P\b", line[:head.start()])[-1]
                if _PLAN.search(context):
                    continue
            code = head["drug"] or ""
            if code == "E":
                code = ""  # Eylea strength unknown
            side = _eye(head["eye"])
            charge = _bill(head["before"]) or _bill(head["after"]) or code
            pos = head.end()
            while match := _DATES.match(line, pos):
                day = _date(match["date"])
                if day and (not observed or day <= observed):
                    # Show only the clause and the corresponding date, even
                    # when a single IVI heading is followed by several dates.
                    end = match.end("note") if match["note"] else match.end("date")
                    excerpt = original[head.start():head.end()].strip() + " " + original[pos:end]
                    yield day, _Evidence("SOAP", observed, side, code,
                                         _bill(match["note"]) or charge, excerpt, soap_id=soap_id)
                pos = match.end()


def _entry(row):
    return row.get("name") or row.get("raw_text") or ""


def _prescription(med, day, soap_id):
    name, raw, route = (str(med.get(k) or "").strip() for k in ("name", "raw_text", "route"))
    code = _drug(name) or _drug(raw)
    if not code and not re.search(r"EYLEA|AFLIBERCEPT", _norm(name + " " + raw)):
        return None
    # IVR and IVL identify the application, not the injection. Keep the route
    # visible even when it is only available in the structured prescription.
    text = raw or name
    if name and _norm(name) not in _norm(text):
        text = name + " · " + text
    if route and _norm(route) not in _norm(text):
        text += " · " + route
    routes = re.findall(r"(?<![A-Z0-9])IV[RL](?![A-Z0-9])", _norm(" ".join((name, raw, route))))
    side = _only(_APPLICATION_EYES[r] for r in routes) if routes else _eye(name or raw)
    return _Evidence("藥囑", day, "", billing=code, text=text, soap_id=soap_id, application_eye=side)


def _narratives(soap, structure):
    # Never scan the duplicate printed summary alongside structured SOAP.
    notes = [structure.get(k) for k in ("subjective", "objective", "assessment", "plan", "assessment_plan")]
    if any(notes):
        return filter(None, notes)
    # Older notes can be missing section names. Also remove known raw table
    # rows in case the system omitted a header from the printed summary.
    rows = {_norm(item.get(key)).strip() for part in ("medications", "orders")
            for item in structure.get(part) or [] for key in ("name", "raw_text")}
    text = "\n".join(line for line in (soap.get("soap") or "").splitlines()
                     if _norm(line).strip() not in rows)
    return [text]


def _observations(patient, *, start=0):
    for index, visit in enumerate(patient.get("visits") or [], start):
        day = _date((visit.get("visit") or {}).get("visit_date"))
        soap_id = f"soap-{index}"
        soap = visit.get("soap") or {}
        structure = soap.get("soap_structure") or {}
        for text in _narratives(soap, structure):
            yield from _history(text, day, soap_id)
        for med in structure.get("medications") or []:
            if prescription := _prescription(med, day, soap_id):
                yield day, prescription

    for record in (patient.get("surgery") or {}).get("records") or []:
        day = _date(record.get("surgery_date"))
        procedure = record.get("procedure") or ""
        for title in record.get("titles") or [""]:
            excerpt = " · ".join(dict.fromkeys(filter(None, [procedure, title])))
            text = _norm(excerpt)
            if (_PROCEDURE.search(text) or _drug(text)) and not _PLAN.search(text):
                yield day, _Evidence("手術紀錄", day, _eye(text), _drug(text), text=excerpt)


def _procedure_days(patient):
    """A billed procedure confirms a visit only. Its metadata never identifies a drug or eye."""
    for visit in patient.get("visits") or []:
        structure = (visit.get("soap") or {}).get("soap_structure") or {}
        for order in structure.get("orders") or []:
            text = _norm(_entry(order))
            if _PROCEDURE.search(text) and not _PLAN.search(text):
                yield _date((visit.get("visit") or {}).get("visit_date"))
                break

    for order in patient.get("orders") or []:
        name = _norm(order.get("name"))
        if order.get("report_status") == "not_executed" or not _PROCEDURE.search(name):
            continue
        if not _PLAN.search(_norm(order.get("status")) + " " + name):
            yield (_date(order.get("execution_date")) or _date(order.get("visit_date"))
                   or _date(order.get("order_date")))


def _sides(records):
    """Use the latest explicit unilateral SOAP, without losing a documented pair."""
    soap_visits = defaultdict(set)
    operative = set()
    for r in records:
        if not r.eye:
            continue
        eyes = ("OD", "OS") if r.eye == "OU" else (r.eye,)
        if r.source == "SOAP":
            soap_visits[r.recorded].update(eyes)
        elif r.source == "手術紀錄":
            operative.update(eyes)
    if not soap_visits:
        return operative or {""}, ""
    # A single visit recording OU or both eyes explicitly establishes a pair.
    # Opposite unilateral retellings alone instead describe one disputed event.
    latest = soap_visits[max(soap_visits)]
    chosen = next((eyes for eyes in soap_visits.values() if len(eyes) == 2), latest)
    if len(chosen) == 1 and any(eyes != chosen for eyes in soap_visits.values()):
        return chosen, "歷次 SOAP 眼別不一致，請核對"
    return chosen, "眼別不一致，請核對" if operative and operative != chosen else ""


def _event(day, eye, records, side_warning, bilateral, confirmed):
    # Prescription laterality never identifies or contradicts the actual eye.
    prescriptions = [r for r in records if r.source == "藥囑"]
    relevant = [r for r in records if r.source != "藥囑" and
                ((side_warning and not bilateral) or r.eye in ("", eye, "OU"))]
    usable = [r for r in relevant if r.eye in (eye, "OU") or (not r.eye and not bilateral)]
    # Records are ranked by source and then newest first. Only a stated value
    # can supersede an earlier one, and never take a value from the other eye.
    drugs = [r.drug for r in usable if r.drug]
    soap_bills = [r.billing for r in usable if r.billing]
    bills = [r.billing for r in prescriptions if r.billing and (not bilateral or r.application_eye == eye)]
    warnings = []
    if side_warning:
        warnings.append(side_warning)
    elif not eye:
        warnings.append("眼別未確認")
    if len({r.drug for r in relevant if r.drug}) > 1:
        soap = {r.drug for r in relevant if r.source == "SOAP" and r.drug}
        warnings.append(("SOAP " if len(soap) > 1 else "") + "實際藥物記載不一致")
    if not drugs:
        warnings.append("實際藥物未確認")
    if len(set(soap_bills + bills)) > 1:
        warnings.append(("SOAP " if len(set(soap_bills)) > 1 else "") + "計價記載不一致")
    if bilateral and (any(not r.eye and (r.drug or r.billing) for r in relevant)
                      or any(r.application_eye not in ("OD", "OS") and r.billing for r in prescriptions)):
        warnings.append("雙眼同日有未分眼的用藥紀錄")
    return {
        "id": f"ivi-{day}-{eye or 'unknown'}", "date": day, "eye": eye,
        "drug": drugs[0] if drugs else "", "billing": soap_bills[0] if soap_bills else _only(bills),
        "warning": "、".join(warnings),
        "procedure_confirmed": confirmed,
        # Include both sides for verification even when editing only one eye.
        "sources": list(dict.fromkeys(r.source for r in records)),
        "evidence": [{"date": day, **vars(r)} for r in records],
    }


def extract(patient: dict) -> list[dict]:
    """Return one editable candidate per eye and day, or one unresolved side."""
    confirmed = set(filter(None, _procedure_days(patient)))
    return _resolve(confirmed, _observations(patient))


def _resolve(confirmed, observations):
    days = defaultdict(dict, {d: {} for d in confirmed})
    for day, evidence in observations:
        if day:
            days[day][evidence] = None
    events = []
    for day, records in sorted(days.items()):
        if day not in confirmed and all(r.source == "藥囑" for r in records):
            continue
        records = sorted(records, key=lambda r: r.recorded, reverse=True)
        records.sort(key=lambda r: _RANK[r.source])
        sides, side_warning = _sides(records)
        for side in sorted(sides):
            events.append(_event(day, side, records, side_warning, len(sides) > 1, day in confirmed))
    return events


def _sources(patient):
    """Sign only IVI evidence, never the JPEGs, scans, acuity or provenance metadata.

    A SOAP's ordinal must match clinical_records even for same-day appointments.
    A reordering therefore invalidates the affected evidence links.
    """
    for index, visit in enumerate(patient["visits"]):
        soap = visit.get("soap") or {}
        if soap:
            signature = digest([IVI_REVISION, visit["visit"].get("visit_date"),
                                soap.get("soap"), soap.get("soap_structure")])
            yield f"soap-{index}", signature, {"visits": [visit]}, index
    surgery = (patient.get("surgery") or {}).get("records") or []
    if surgery:
        titles = [(r.get("surgery_date"), r.get("procedure"), r.get("titles")) for r in surgery]
        yield "surgery", digest([IVI_REVISION, titles]), {"surgery": {"records": surgery}}, 0
    # A billed procedure can promote a previously unconfirmed prescription.
    # An updated OCT, even with a new report status, cannot.
    days = sorted(set(filter(None, _procedure_days({"orders": patient["orders"]}))))
    if days:
        yield "procedures", digest([IVI_REVISION, days]), {"orders": patient["orders"]}, 0


def update_events(db, patient, previous=None):
    """Persist evidence per source and re-resolve only affected injection dates.

    The table belongs to the same transaction as the subject projection. It
    includes *unconfirmed* prescriptions that do not yet produce an event.
    """
    mrn = patient["mrn"]
    saved = dict(db.execute("SELECT source,signature FROM ivi_sources WHERE mrn=?", (mrn,)))
    sources = {key: (signature, part, index) for key, signature, part, index in _sources(patient)}
    stale = {key for key, (signature, _, _) in sources.items() if saved.get(key) != signature}
    removed = saved.keys() - sources.keys()
    rebuild = not previous or previous.get("ivi_revision") != IVI_REVISION or (not saved and bool(previous["events"]))
    if not rebuild and not stale and not removed:
        return previous["events"]

    # Keep the common image-only path above free of evidence deserialization.
    old = {key: json.loads(data) for key, data in
           db.execute("SELECT source,data FROM ivi_sources WHERE mrn=?", (mrn,))}
    changed_days = set()
    for key in stale | removed:
        changed_days.update(old.get(key, {}))
    db.executemany("DELETE FROM ivi_sources WHERE mrn=? AND source=?", [(mrn, key) for key in removed])
    updates = []
    for key in stale:
        signature, part, index = sources[key]
        entries = {}
        for day in filter(None, _procedure_days(part)):
            entries[day] = [True, []]
        for day, item in _observations(part, start=index):
            if day:
                entries.setdefault(day, [False, []])[1].append(vars(item))
        old[key] = entries
        changed_days.update(entries)
        updates.append((mrn, key, signature, encoded(entries)))
    if updates:
        db.executemany("INSERT OR REPLACE INTO ivi_sources VALUES(?,?,?,?)", updates)

    confirmed, observations = set(), []
    for key in sources:
        for day, (billed, rows) in old[key].items():
            if rebuild or day in changed_days:
                if billed:
                    confirmed.add(day)
                observations.extend((day, _Evidence(**row)) for row in rows)
    current = _resolve(confirmed, observations)
    # Both eyes deliberately share the same evidence. Store it once per
    # original date and leave only lightweight event headers in the timeline.
    evidence = {}
    for event in current:
        rows = event.pop("evidence")
        event["lazy_evidence"] = bool(rows)
        if rows:
            evidence[event["date"]] = rows
    if rebuild:
        db.execute("DELETE FROM ivi_evidence WHERE mrn=?", (mrn,))
    else:
        db.executemany("DELETE FROM ivi_evidence WHERE mrn=? AND day=?",
                       [(mrn, day) for day in changed_days - evidence.keys()])
    if evidence:
        db.executemany("INSERT OR REPLACE INTO ivi_evidence VALUES(?,?,?)",
                       [(mrn, day, encoded(rows)) for day, rows in evidence.items()])
    if not rebuild:
        current.extend(r for r in previous["events"] if r["date"] not in changed_days)
        current.sort(key=lambda r: r["date"])
    return current


_AGREED = {"同意備查", "同意", "已核准", "核准", "審查通過"}
_PARTIAL = {"部分同意", "部分核准"}
_POSITIVE = _AGREED | _PARTIAL | {"改核"}


def _field(record, name, key):
    value = record.get(name)
    if value is None or not str(value).strip():
        value = (record.get("fields") or {}).get(key)
    return "" if value is None else str(value).strip()


def _decision(record):
    code = _field(record, "verify_code", "VerifyCode")
    if code in REVIEW_DECISIONS:
        return REVIEW_DECISIONS[code]
    label = str(record.get("review_label") or "").strip()
    if label and label != "未辨識":
        return label
    if record.get("approved") is True:
        return "已核准"
    if record.get("approved") is False:
        return "未核准"
    return "未辨識" if code else ""


def _verified_quantity(order):
    # ApplyQty, NewApplyQty, Dose and OrderQty do not express the decision.
    raw = order.get("VerifyQty")
    value = str(raw).strip() if raw is not None else ""
    if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,12})?", value):
        return None
    quantity = float(value)
    return int(quantity) if quantity.is_integer() else quantity


def _approvals(orders, names, decision):
    approved, warnings = [], []
    for order, name in zip(orders, names, strict=True):
        raw = order.get("VerifyCode")
        code = str(raw).strip() if raw is not None else ""
        item = REVIEW_DECISIONS.get(code, "未辨識") if code else ""
        count = _verified_quantity(order)
        changed = item == "改核" or (
            decision == "改核" and (not item or len(orders) == 1 or bool(order.get("NewOrderName"))))
        drug = _drug(order.get("NewOrderName")) if changed else _drug(name)
        if not drug and not (_drug(name) or re.search(r"EYLEA|AFLIBERCEPT", _norm(name))):
            continue
        # A partial case does not approve all requested drugs. Use only an
        # affirmative line decision or an explicit positive verified quantity.
        if decision not in ("", "未辨識") and decision not in _POSITIVE and item in _POSITIVE:
            warnings.append("案件與醫囑審查結果不一致，請核對。")
            continue
        if item and item not in _POSITIVE:
            if decision in _AGREED or count:
                warnings.append("案件與醫囑審查結果不一致，請核對。")
            continue
        if not item and (decision not in _POSITIVE or (decision in _PARTIAL and not count)):
            continue
        if not drug:
            warnings.append("改核藥品未確認，請核對。" if changed else "核准藥品規格未確認，請核對。")
        if count == 0 or (count is None and str(order.get("VerifyQty") or "").strip()):
            warnings.append("核准數量異常，請核對。")
        unit = str(order.get("VerifyQtyUnit") or order.get("ApplyQtyUnit") or "").strip()
        approved.append({"drug": drug, "count": count, "unit": unit, "status": item or decision})
    return approved, "".join(dict.fromkeys(warnings))


def review_summaries(patient: dict) -> list[dict]:
    """Review decisions are context only. Never promote an approval to an injection."""
    results = []
    for row in (patient.get("reviews") or {}).get("records") or []:
        detail, case = row.get("detail") or {}, row.get("case") or {}
        fields = {**(case.get("fields") or {}), **(detail.get("fields") or {})}
        orders = (row.get("orders") or {}).get("rows") or []
        names = [" ".join(str(o.get(k) or "") for k in ("OrderName", "NHINameE")).strip()
                 for o in orders]
        text = str(fields.get("ApplyText") or fields.get("OrderName") or "、".join(filter(None, names)))
        drugs = {d for name in names if (d := _drug(name))}
        drug = _only(drugs) if drugs else _drug(text)
        if row.get("category") != "ivi_candidate" and not (drugs or drug or _PROCEDURE.search(_norm(text))):
            continue
        status = _decision(detail) or _decision(case)
        application = (_field(detail, "application_status", "ApplyStatus")
                       or _field(case, "application_status", "ApplyStatus"))
        processing = (_field(detail, "processing_status", "ApplyFinishFlag")
                      or _field(case, "processing_status", "ApplyFinishFlag"))
        approvals, warning = _approvals(orders, names, status)
        sequence = row.get("apply_seq") or (case.get("reference") or {}).get("apply_seq")
        results.append({
            **({"id": hashlib.sha256(str(sequence).encode()).hexdigest()[:24]} if sequence else {}),
            "date": _date(detail.get("application_date") or case.get("application_date")),
            "drug": drug, "eye": _eye(text),
            "status": status or "未提供",
            "application_status": {"Y": "完成", "T": "暫存"}.get(application, application or "未提供"),
            "processing_status": {"F": "上傳完成"}.get(processing, processing or "未提供"),
            "approvals": approvals, "warning": warning, "text": text,
        })
    return sorted(results, key=lambda r: r["date"], reverse=True)
