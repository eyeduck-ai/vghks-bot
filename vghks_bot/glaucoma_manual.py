"""Patient annotations, independent of hospital records and automatic detection."""
from __future__ import annotations

import uuid
from datetime import date

from .analysis_store import digest
from .glaucoma_drugs import drug_options

DOCUMENT = "glaucoma_manual"
_SURGERIES = {"iridotomy": "Iridotomy", "trabeculectomy": "Trabeculectomy"}
_MECHANISMS = ("prostaglandin", "beta", "alpha", "cai", "hyperosmotic", "other")


def _text(value, limit, *, required=False):
    if (not isinstance(value, str) or len(value) > limit or required and not value.strip()
            or any(not ch.isprintable() and ch not in "\n\r\t\u3000" for ch in value)):
        raise ValueError(f"請核對手動事件欄位，長度不得超過 {limit} 字。")
    return value.strip()


def _date(value):
    try:
        if date.fromisoformat(value).isoformat() == value:
            return value
    except (TypeError, ValueError):
        pass
    raise ValueError("請填寫有效的日期。")


def _medication(change, start):
    drug = _text(change.get("drug"), 80, required=True)
    end = change.get("end", "")
    if end != "" and _date(end) < start:
        raise ValueError("用藥結束日不得早於開始日。")
    product = next((row for row in drug_options() if drug.casefold() in (
        row["drug"].casefold(), row.get("hospital_name", "").casefold())), None)
    if not product:
        mechanisms, oral = change.get("mechanisms", ["other"]), change.get("oral", False)
        if (not isinstance(oral, bool) or not isinstance(mechanisms, list) or not 1 <= len(mechanisms) <= 2
                or any(key not in _MECHANISMS for key in mechanisms) or len(set(mechanisms)) != len(mechanisms)
                or "hyperosmotic" in mechanisms and len(mechanisms) != 1):
            raise ValueError("請核對用藥途徑及藥物機轉。")
        product = {"drug": drug, "mechanisms": sorted(mechanisms, key=_MECHANISMS.index),
                   "ingredients": [], "oral": oral}
    return {**product, "frequency": _text(change.get("frequency", ""), 40), "end": end}


def _event(change, key):
    day = _date(change.get("date"))
    eye = change.get("eye", "")
    if eye not in ("", "OD", "OS", "OU"):
        raise ValueError("請核對手動事件眼別。")
    event = {"id": key, "type": change["type"], "date": day, "eye": eye,
             "detail": _text(change.get("detail", ""), 500)}
    if change["type"] == "medication":
        event.update(_medication(change, day))
        if event["oral"] or "hyperosmotic" in event["mechanisms"]:
            event["eye"] = ""
    else:
        kind = change.get("kind")
        if not isinstance(kind, str) or kind not in (*_SURGERIES, "other"):
            raise ValueError("請選擇手術類型。")
        event.update(kind=kind, label=_SURGERIES.get(kind) or _text(change.get("label"), 80, required=True))
    return event


def version(scope, document):
    # Bind even a first edit to the account, source, cohort revision and patient.
    return digest([scope, document.get("version")])


def changed(scope, document, values):
    if values.get("manual_version") != version(scope, document):
        raise ValueError("手動事件已變更，請重新載入病程後再核對。")
    change = values.get("change")
    if not isinstance(change, dict) or change.get("type") not in ("medication", "surgery", "delete"):
        raise ValueError("請選擇手動事件類型。")
    events = dict(document.get("events", {}))
    key = change.get("id", "")
    delete = change["type"] == "delete"
    if (not isinstance(key, str) or (delete or key) and key not in events
            or key and not delete and events[key]["type"] != change["type"]):
        raise ValueError("找不到手動事件，請重新載入病程後再核對。")
    if delete:
        del events[key]
    else:
        key = key or "manual-" + uuid.uuid4().hex
        events[key] = _event(change, key)
    # Keep a new revision even when deleting the last annotation.
    return {"id": values["mrn"], "version": uuid.uuid4().hex, "events": events}
