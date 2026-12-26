"""Patient-bound report manifests. Only finished versions enter the audit trail."""
from __future__ import annotations

import json

from .retina_case import apply_image_edits
from .retina_download.archive import digest, encoded
from .settings import timestamp


def complete_manifest(order):
    if order.get("selection") != "selected":
        return False
    if order.get("report_status") not in {"ready", "no_data"}:
        return False
    attachments = order.get("attachments") or []
    if order.get("issues"):
        # The clinical collector also warns on a *verified* EMPTY study.
        # Preserve that warning without reviving a superseded image.
        return (not attachments and order.get("manifest_complete") is True
                and order["issues"] == ["NO_DOWNLOADABLE_ATTACHMENT"])
    # Older downloads had no explicit flag. Accept a successful non-empty
    # manifest but never infer a removal from a missing link.
    if not order.get("manifest_complete", bool(attachments)):
        return False
    return all(a.get("status") == "ready" for a in attachments)


def archive_manifest(db, patient, data, *, replace=False, previous=None):
    """Save the verified order, text and image IDs. Pixels stay in blobs once.

    A progressive batch can temporarily show A+B+C while replacing A+B by
    B+C. Neither that intermediate union nor a failed branch is a version.
    """
    mrn = patient["mrn"]
    old = {o["id"]: o for o in previous["orders"]} if previous else {}
    completed, removed = set(), set()
    for order in patient["orders"]:
        if old.get(order["id"]) == order:
            continue
        if complete_manifest(order):
            completed.add(digest(["report", order["id"]])[:24])
        elif order.get("report_status") == "not_executed":
            removed.add(digest(["report", order["id"]])[:24])
    if not (completed or removed or replace):
        return
    live = dict(db.execute("SELECT report,signature FROM report_versions WHERE mrn=? AND superseded IS NULL",
                           (mrn,)))
    fresh = []
    for day in data["dates"]:
        for report in day["reports"]:
            rid = report["id"]
            if rid not in completed:
                continue
            snapshot = {**report, "date": day["date"]}
            signature = digest(snapshot)
            if live.get(rid) != signature:
                if rid in live:
                    removed.add(rid)
                fresh.append((mrn, rid, signature, encoded(snapshot)))
    if replace:
        removed.update(live.keys() - completed)
    if removed:
        rev, = db.execute("SELECT COALESCE(MAX(revision),0) FROM changes WHERE mrn=?", (mrn,)).fetchone()
        now = timestamp()
        db.executemany("""UPDATE report_versions SET superseded=?,edit_revision=?
                          WHERE mrn=? AND report=? AND superseded IS NULL""",
                       [(now, rev, mrn, rid) for rid in removed])
    if fresh:
        db.executemany("INSERT INTO report_versions(mrn,report,signature,data) VALUES(?,?,?,?)", fresh)


def image_edit(edits, reviewed, key, value):
    """Replay field updates per image and eye, including older CST-only saves."""
    edit = json.loads(value)
    scope = (key, edit["eye"])
    previous = reviewed.get(scope, {})
    if "sectors" in edit:
        # An explicit blank restores the candidate for just this sector.
        values = {**previous.get("sectors", {}), **edit["sectors"]}
        edit["sectors"] = {name: v for name, v in values.items() if v is not None}
    reviewed[scope] = edits[key] = {**previous, **edit}


def hide_thickness(image):
    image.pop("cst", None)
    image.pop("sectors", None)
    image.pop("metrics_status", None)
    image.update(metrics=[], ocr_metrics=[])


def report_history(db, mrn, report_id, *, cst):
    """Restore only the requested report and the edits made before each retirement."""
    if db is None or not db.execute("PRAGMA table_info(report_versions)").fetchone():
        return []
    versions = db.execute("""SELECT revision,superseded,edit_revision,data FROM report_versions
                             WHERE mrn=? AND report=? AND superseded IS NOT NULL ORDER BY revision""",
                          (mrn, report_id)).fetchall()
    if not versions:
        return []
    changes = db.execute("""SELECT revision,key,data FROM changes
                            WHERE mrn=? AND kind='image' AND revision<=? ORDER BY revision""",
                         (mrn, versions[-1][2]))
    predictions = {sha: json.loads(value) for sha, value in db.execute(
        "SELECT sha,prediction FROM blobs WHERE mrn=? AND prediction IS NOT NULL", (mrn,))}
    result, edits, reviewed = [], {}, {}
    change = next(changes, None)
    for revision, superseded, cutoff, raw in versions:
        while change and change[0] <= cutoff:
            image_edit(edits, reviewed, change[1], change[2])
            change = next(changes, None)
        report = json.loads(raw)
        apply_image_edits(report["images"], edits, predictions)
        if not cst:
            for image in report["images"]:
                hide_thickness(image)
        result.append({"revision": revision, "superseded": superseded, "report": report})
    return result[::-1]
