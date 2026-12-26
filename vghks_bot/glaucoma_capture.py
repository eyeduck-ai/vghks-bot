"""Local glaucoma capture and reviewed pages, shared with the ZIP viewer."""
from __future__ import annotations

import hashlib
import math
import uuid

from .analysis_store import digest
from .glaucoma_vision import OCT_VERSION, VF_VERSION
from .image_analysis import ImageAnalysis, Processor
from .retina_vision import supports_cst

_PROCESSORS = {"oct": Processor("glaucoma", OCT_VERSION), "vf": Processor("glaucoma", VF_VERSION)}
_FIELDS = {"oct": {"RNFL": ("µm", 1, 999)},
           "vf": {"MD": ("dB", -99.99, 99.99), "PSD": ("dB", 0, 99.99), "VFI": ("%", 0, 100),
                  "Fovea": ("dB", 0, 99)}}
_LEGACY_FIELDS = ("RNFL", "MD", "PSD", "VFI")
_CHANGED = "擷取資料或來源已變更，請重新開啟報告。"


def _key(report, image):
    return "glaucoma-capture:" + digest([report["kind"], report["id"], image["digest"]])


def _processor(report, image):
    return _PROCESSORS[report["kind"]].identity(image["digest"], image["mime"], report["kind"])


def _reports(course):
    for day in course["dates"]:
        yield from (report for report in day["reports"] if report["kind"] in _FIELDS)


def _version(scope, report, saved):
    return digest([scope, report["id"], report["kind"], report["date"], saved.get("revision")])


def _view(scope, report, image, saved):
    # A reviewed page can be deliberately empty. Preserve it when upgrading OCR.
    edits = saved.get("reviewed", {})
    original = saved.get("original", [])
    # A page reviewed in a prior version does not cover newly supported fields.
    covered = saved.get("review_fields", {})
    metrics = [dict(item, verified=False) for item in original
               if str(item["page"]) not in edits or item["name"] not in covered.get(str(item["page"]), _LEGACY_FIELDS)]
    boxes = {(m["page"], m["name"], m["eye"]): m["bbox"] for m in original if m.get("bbox")}
    for page in edits.values():
        for row in page:
            box = boxes.get((row["page"], row["name"], row["eye"]))
            metrics.append(dict(row, verified=True, **({"bbox": box} if box else {})))
    return {"status": saved["status"], "page_count": saved["page_count"], "original": original,
            "metrics": metrics, "version": _version(scope, report, saved),
            "stale": saved.get("processor") != _processor(report, image)}


def project(course, scope, editable, *, store=None, cache=None):
    """Only expose captures for currently visible and authorized attachments."""
    enabled = supports_cst() and (editable or store is None)
    course["ocr"] = {"enabled": enabled, "auto": enabled and store is not None, "editable": editable}
    if store is not None:
        keys = (_key(r, i) for r in _reports(course) for i in r["images"])
        cache = {k: step["payload"] for k, step in store.steps_for(course["mrn"], keys).items()}
    for report in _reports(course):
        report["capture_version"] = _version(scope, report, {})
        for image in report["images"]:
            if saved := cache.get(_key(report, image)):
                image["capture"] = _view(scope, report, image, saved)
    return course


def _fields(kind, page, rows):
    mapping = _FIELDS[kind]
    if not isinstance(rows, list) or len(rows) > 2 * len(mapping):
        raise ValueError("請核對數據欄位。")
    items = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("page", page) != page:
            raise ValueError("請核對擷取頁碼。")
        name, eye, value = row.get("name"), row.get("eye"), row.get("value")
        if (not isinstance(name, str) or name not in mapping or eye not in ("OD", "OS")
                or (name, eye) in items):
            raise ValueError("請核對項目、眼別與數值。")
        unit, low, high = mapping[name]
        if name != "Fovea" or value not in ("Off", "<0"):
            digits = 2 if name in ("MD", "PSD") else 0
            if (type(value) not in (int, float) or not low <= value <= high
                    or not math.isfinite(value) or round(value, digits) != value):
                raise ValueError(f"請核對 {name} 的數值與小數位數。")
        items[name, eye] = {"page": page, "name": name, "eye": eye, "value": value, "unit": unit}
    return list(items.values())


def _process(action, values, scope, report, image, saved, load, active, meter=None):
    engine = ImageAnalysis(meter)
    if report["kind"] not in _FIELDS:
        raise ValueError("僅支援 OCT 和 VF 報告。")
    if action == "extract":
        if not supports_cst():
            raise ValueError("本版本未包含 OCR。")
        processor = _processor(report, image)
        if saved.get("processor") == processor:
            engine.hit("glaucoma")
            return saved
        result = engine.glaucoma(load(), image["mime"], report["kind"], active=active)
        return {**result, "processor": processor, "reviewed": saved.get("reviewed", {}),
                "review_fields": saved.get("review_fields", {}),
                "revision": uuid.uuid4().hex}

    if action != "verify" or values.get("version") != _version(scope, report, saved):
        raise ValueError(_CHANGED)
    if not saved:
        count = 1
        if image["mime"] == "application/pdf":
            from .retina_workbench import pdf_asset

            count = pdf_asset(load(), "0")[0]["pages"]
        saved = {"status": "unknown", "original": [], "page_count": count}
    page = values.get("page")
    if type(page) is not int or not 1 <= page <= saved["page_count"]:
        raise ValueError("請核對擷取頁碼。")
    fields = _fields(report["kind"], page, values.get("metrics"))
    return {**saved, "revision": uuid.uuid4().hex, "reviewed": {**saved.get("reviewed", {}), str(page): fields},
            "review_fields": {**saved.get("review_fields", {}), str(page): list(_FIELDS[report["kind"]])}}


def _source(reports, values):
    for report in reports:
        if report["id"] == values.get("report_id") and report["kind"] in _FIELDS:
            for image in report["images"]:
                if image["digest"] == values.get("id"):
                    return report, image
    raise ValueError("找不到此病人的 OCT 或 VF 附件。")


def handle(app, action, values):
    """No database transaction or workspace lock is held during inference."""
    from .glaucoma import _manual_state, _member, _visits
    from .glaucoma import _reports as reports

    store = app.analysis.store
    context = app.root.context_token

    def active():
        app._available()
        if not app.entered or app.root.read_only or app.root.context_token != context:
            raise ValueError("目前無法擷取或編修資料。")

    def snapshot(db):
        active()
        mrn = _member(app, values)
        scope, _ = _manual_state(app, db, values["cohort_id"], mrn)
        report, image = _source(reports(app, mrn, _visits(app, mrn), set(), reference=values.get("report_id")), values)
        step = store.step(mrn, _key(report, image))
        return scope, report, image, step["payload"] if step else {}

    with store.library.read_snapshot() as db:
        scope, report, image, saved = snapshot(db)

    def load():
        path, mime = store.asset(image["digest"])
        data = path.read_bytes()
        if mime != image["mime"] or hashlib.sha256(data).hexdigest() != image["digest"]:
            raise ValueError("附件校驗失敗。")
        return data

    result = _process(action, values, scope, report, image, saved, load, active, app.gateway.performance)
    with app.lock, store.library.batch() as db:
        current, source, asset, previous = snapshot(db)
        if (scope != current or asset != image or _version(scope, report, saved) != _version(current, source, previous)):
            raise ValueError(_CHANGED)
        if result is not saved:
            store.save_step(values["mrn"], _key(report, image), "glaucoma_capture", result, app.username, version=False)
        return {"capture": _view(scope, report, image, result)}


def offline(app, action, values, context):
    """The viewer retains results only for the open archive."""
    def active():
        if app.stopped.is_set() or context != app.context or values.get("cohort_id") != app.cohort:
            raise ValueError(_CHANGED)

    with app.lock:
        active()
        if action == "verify" and app.retina is None:
            raise ValueError("此資料包僅供檢閱。")
        mrn = values.get("mrn")
        report, image = _source(_reports(app.archive.read(mrn)), values)
        scope = (context, app.account, app.cohort, mrn)
        key = _key(report, image)
        cache = app.captures.setdefault(mrn, {})
        saved = cache.get(key, {})
        archive = app.archive

    def load():
        return archive.asset(mrn, report["id"], image["digest"])[0]

    result = _process(action, values, scope, report, image, saved, load, active)
    with app.lock:
        active()
        if saved != cache.get(key, {}):
            raise ValueError(_CHANGED)
        cache[key] = result
        return {"capture": _view(scope, report, image, result)}
