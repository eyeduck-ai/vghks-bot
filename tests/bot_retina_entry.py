"""Run with the project Python and an optional second Python with Playwright.

    python -B tests/bot_retina_entry.py [--browser-python python] [--preview-dir folder]

Both temporary servers use synthetic data. Edge can only access the current
loopback server. Optional previews contain only those synthetic examples.
"""
from __future__ import annotations

import argparse
import calendar
import json
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

from bot_sidebar_entry import (
    CANVAS,
    CURRENT_PATIENT,
    NAVY,
    check_current_patient,
    check_navigation,
    check_toggle_contrast,
)

FIRST, SECOND = "00000001", "00000002"


def prepare(app, folder):
    from vghks_sdk.models import NumericHistoryReport

    from vghks_bot.retina_case import EXAMS, all_images
    from vghks_bot.retina_download import demo
    from vghks_bot.retina_download.archive import checkpoints, export_zip, filtered
    from vghks_bot.retina_download.collect import Patient
    from vghks_bot.retina_download.job import Job

    key = app.login({"username": "TEST", "password": "synthetic", "remember": True})["account"]["id"]
    work = app.workspace(key)
    profiles = [{"mrn": FIRST, "name": "合成病人1", "age": "54", "sex": "女"},
                {"mrn": SECOND, "name": "合成病人2", "age": "68", "sex": "男"}]
    for member in profiles:
        work.review.db.save("profile", {**member, "id": member["mrn"], "status": "resolved"})
    work.review.db.save("draft", {"id": "current", "manual": profiles})
    work.review.save_set({"name": "合成清單", "mrns": FIRST + "\n" + SECOND})

    # Seed only the second person's images. The first should have no local timeline.
    job = Job(folder, [FIRST, SECOND, "DEMO3", "DEMO4"], connector=demo.connect)
    library = work.retina.library
    with demo.connect(None, job) as sdk, checkpoints(folder, "synthetic") as cache:
        # A broad VA index and cumulative SOAP can reach beyond the two recent visits.
        old_va = demo._FOLLOWUP - timedelta(days=730)
        old_ivi = demo._FOLLOWUP - timedelta(days=1460)
        sdk.records.get_numeric_history = lambda mrn, query: NumericHistoryReport(
            mrn, demo._tables(old_va, demo._FIRST, demo._FOLLOWUP))
        sdk.records.get_soap = lambda case: replace(
            demo._soap(case), subjective=f"s/p IVI-V OD {old_ivi:%Y%m%d}, {demo._FIRST:%Y%m%d}")
        rows = []
        for i, mrn in enumerate(job.mrns, 1):
            patient = Patient(job, sdk, cache, i, mrn)
            if i <= 2:
                patient.scan()
                patient.download(set(EXAMS))
            else:
                patient.skipped = True
            rows.append(patient.result())
        bundle = export_zip(folder, cache.root, rows, EXAMS, demo=True)
        library.save_live(filtered(rows[1], export=True), cache.root)
        # An existing local archive outside the transferred cohort is still readable.
        local = Patient(job, sdk, cache, 3, job.mrns[2])
        local.collect_default()
        library.save_live(filtered(local.result(), export=True), cache.root)
    chart = library.read(SECOND)
    for index, image in enumerate(all_images(chart)):
        chart = library.annotate(SECOND, chart["version"], {
            "kind": "image", "id": image["id"], "eye": ("OD", "OS")[index % 2]})
    return key, bundle


def patient(frame, mrn):
    return frame.locator(f'#r-rows button[data-patient-mrn="{mrn}"]')


def check_rail(page, frame, preview):
    from playwright.sync_api import expect

    toggle = frame.locator("#r-toggle")
    rail = frame.locator("#r-patients")
    expect(rail).to_be_visible()
    expect(patient(frame, SECOND)).to_have_attribute("aria-current", "true")
    area = frame.locator(".rt")
    width = area.bounding_box()["width"]
    rail_width = rail.bounding_box()["width"]
    assert 140 <= rail_width <= 160
    for edge in ("top", "bottom"):
        toggle.click()
        expect(rail).to_be_hidden()
        expect(toggle).to_have_accessible_name("展開病人清單")
        assert area.bounding_box()["width"] >= width + rail_width - 2
        if edge == "bottom":
            toggle.evaluate("el => window.scrollTo(0, document.documentElement.scrollHeight)")
        height = toggle.evaluate("el => window.innerHeight")
        assert abs(toggle.bounding_box()["height"] - height) < 2
        if preview and edge == "top":
            page.screenshot(path=preview / "ivi-patients-collapsed.png")
        toggle.click(position={"x": 5, "y": 6 if edge == "top" else height - 6})
        expect(rail).to_be_visible()
        expect(patient(frame, SECOND)).to_have_attribute("aria-current", "true")
    toggle.evaluate("el => window.scrollTo(0, 0)")
    expect(frame.locator("#r-patient")).to_contain_text(SECOND)
    search = frame.locator("#r-search")
    search.fill("找不到的病人")
    expect(frame.locator(".patient-rail-empty")).to_be_visible()
    search.fill(SECOND)
    expect(frame.locator("#r-rows button")).to_have_count(1)
    search.fill("")
    search.blur()
    if preview:
        page.screenshot(path=preview / "ivi-patients-expanded.png")


def check_handoff(page, queue, preview):
    """Exercise both paths through the main workspace, including a real local worklist."""
    from playwright.sync_api import expect

    frame = page.frame_locator("#moduleFrame")
    source = page.locator("#moduleFrame").get_attribute("data-cohort")
    first, second = [frame.locator(f'input[data-handoff-mrn="{mrn}"]') for mrn in (FIRST, SECOND)]
    send, clear = frame.locator("#r-handoff"), frame.locator("#r-clear-selection")
    dialog = page.locator("#handoffDialog")
    calls, reads = queue.calls.copy(), queue.reads.copy()
    expect(send).to_be_disabled()
    first.check()
    first.press("ArrowDown")
    expect(second).to_be_focused()
    frame.locator("#r-search").fill(SECOND)
    second.check()
    expect(frame.locator("#r-selection-count")).to_have_text("已選 2 位")
    frame.locator("#r-search").fill("")
    frame.locator("#r-local").click()
    expect(frame.locator("#r-patient-actions")).to_be_hidden()
    expect(frame.locator("#r-rows input[data-handoff-mrn]")).to_have_count(0)
    frame.locator("#r-cohort").click()
    expect(first).to_be_checked()
    expect(second).to_be_checked()
    expect(patient(frame, SECOND)).to_have_attribute("aria-current", "true")
    check_current_patient(frame.locator('.patient-rail-row:has([aria-current="true"])'))
    expect(first).to_have_css("accent-color", NAVY)
    checked = frame.locator(f'.patient-rail-row:has(input[data-handoff-mrn="{FIRST}"])')
    expect(checked).not_to_have_css("background-color", CURRENT_PATIENT)
    if preview:
        page.screenshot(path=preview / "ivi-transfer-selection.png")
    send.click()
    expect(dialog).to_be_visible()
    expect(page.locator("#handoffPatient")).to_contain_text("2 位")
    assert page.locator("#handoffModule option").evaluate_all(
        "options => options.map(o => o.value)") == ["review", "cataract", "glaucoma", "surgery"]
    page.locator("#handoffModule").select_option("cataract")
    with page.expect_response("**/tools/handoff") as saved:
        page.locator("#handoffAdd").click()
    assert saved.value.ok
    assert saved.value.request.post_data_json == {
        "source_cohort_id": source, "source_module": "retina", "module": "cataract", "mrns": [FIRST, SECOND]}
    assert [m["mrn"] for m in saved.value.json()["worklist"]["members"]] == [FIRST, SECOND]
    expect(dialog).to_be_hidden()
    expect(patient(frame, SECOND)).to_have_attribute("aria-current", "true")
    clear.click()
    expect(first).not_to_be_checked()
    expect(second).not_to_be_checked()
    expect(send).to_be_disabled()
    assert (queue.calls, queue.reads) == (calls, reads)

    # The second path switches tools and passes exactly the checked subset.
    first.check()
    send.click()
    page.locator("#handoffModule").select_option("surgery")
    with page.expect_response("**/tools/handoff") as opened:
        page.locator("#handoffOpen").click()
    assert opened.value.request.post_data_json["mrns"] == [FIRST]
    expect(page.locator("#toolWorkspaceLabel")).to_have_text("刀表更新")
    checks = frame.locator("#analysisPatientRows input[data-handoff-mrn]")
    expect(checks).to_have_count(1)
    expect(checks).to_have_attribute("data-handoff-mrn", FIRST)
    checks.check()
    frame.locator("#analysisHandoffSelected").click()
    expect(dialog).to_be_visible()
    page.locator("#handoffModule").select_option("cataract")
    with page.expect_response("**/tools/handoff") as staged:
        page.locator("#handoffAdd").click()
    assert staged.value.ok and staged.value.request.post_data_json["source_module"] == "surgery"
    expect(dialog).to_be_hidden()
    expect(checks).to_be_checked()
    assert (queue.calls, queue.reads) == (calls, reads)


class SyntheticQueue:
    """Hold the worker at deterministic boundaries, never send a real acquisition request."""

    url = "**/analysis/retina/"

    def __init__(self, page):
        self.calls, self.reads = [], []
        self.period = None
        self.review_calls = []
        self.review_status = {"mrn": SECOND, "state": "loading", "message": "補查事審中"}
        self.status = {"active": False}
        self.batch = {}
        page.route(self.url + "queue", self.command)
        page.route(self.url + "refresh", self.refresh)
        page.route(self.url + "access", self.access)
        page.route(self.url + "reviews*", self.reviews)
        page.route(self.url + "status", lambda route: route.fulfill(json=self.status))
        page.on("request", lambda req: self.reads.append(req.post_data_json["mrn"])
                if req.url.endswith("/analysis/retina/read") else None)

    def command(self, route):
        body = route.request.post_data_json
        command, cohort, mrn = body["command"], body["cohort"], body.get("mrn")
        self.calls.append((command, mrn))
        if command == "start" and cohort != self.batch.get("cohort"):
            active = FIRST in self.members
            items = {m: {"state": "pending" if active else "done", "revision": 0} for m in self.members}
            self.batch = dict(cohort=cohort, items=items, paused=False, total=len(items), done=0 if active else 1)
            self.status = dict(active=active, kind="queue", queue=self.batch, yielding=active)
            if active:
                self.run(FIRST)
        elif command == "select" and self.batch["items"][mrn]["state"] != "done":
            self.batch["priority"] = mrn
        elif command in ("pause", "resume"):
            self.batch["paused"] = command == "pause"
            self.status["kind"] = "queue"
            self.status["active"] = command == "resume"
            self.batch["items"][self.status["mrn"]]["state"] = "paused" if command == "pause" else "running"
        route.fulfill(json=self.status)

    def run(self, mrn):
        self.status.update(active=True, mrn=mrn, message="讀取影像")
        self.batch["items"][mrn].update(state="running", message="讀取影像", soap=8, images=14)

    def refresh(self, route):
        self.period = route.request.post_data_json
        if self.batch["paused"]:
            self.status.update(kind="refresh", active=True, mrn=self.period["mrn"], revision=0)
        else:
            self.run(self.period["mrn"])
        route.fulfill(json={"ok": True})

    def access(self, route):
        self.answer = route.request.post_data_json
        self.status.pop("prompt")
        route.fulfill(json={"ok": True})

    def reviews(self, route):
        self.review_calls.append((route.request.url.rsplit("/", 1)[1], route.request.post_data_json["mrn"]))
        route.fulfill(json=self.review_status)


def check_progressive(page, frame, queue, preview):
    from playwright.sync_api import expect

    item = queue.batch["items"][SECOND]
    cached = {"id": "review", "date": "2025-08-16", "status": "審查中", "text": "合成事審記錄"}

    def partial(route):
        response = route.fetch()
        body = response.json()
        body.update(partial=True, reviews=[cached])
        older = min((day for day in body["dates"] if day["reports"]), key=lambda day: day["date"])
        report = next(r for r in older["reports"] if r["name"] == "Microsonography")
        report["text"] = "合成報告文字"
        images = report["images"]
        sample = next(img for img in images if img["eye"] == "OD")
        images.append({**sample, "id": "page2"})
        offsets = list(range(-16, 0))
        if item["revision"] == 2:
            images.insert(0, {**sample, "id": "page0"})
            offsets.append(1)
        for n in offsets:
            day = date.fromisoformat(older["date"]) + timedelta(days=n)
            body["dates"].append({"date": day.isoformat(), "reports": [],
                                  "acuity": [{"id": f"va{n}", "eye": "OD", "va": "0.7"}]})
        route.fulfill(response=response, json=body)

    page.route(queue.url + "read", partial)
    try:
        item.update(revision=1)
        expect(frame.locator("#r-partial")).to_be_visible()
        expect(frame.locator(".rt-range-applied")).to_have_count(0)  # Keep the user's all-history choice.
        expect(frame.locator(".rt-fold-report")).to_have_count(0)
        controls = frame.locator(".rt-filter")
        expect(controls.get_by_role("button", name="展開所有欄", exact=True)).to_be_visible()
        expect(controls.get_by_role("button", name="展開所有報告", exact=True)).to_be_enabled()
        card = frame.locator('.rt-report:has(.rt-pages)').first
        turn = card.locator(".rt-next")
        turn.click()
        check = card.locator('input[data-item="page2"]')
        check.uncheck()
        card.locator("details summary").click()
        turn.evaluate("""el => {
            el.closest('.rt-day').scrollIntoView({block:'start'});
            el.closest('.rt-scroll').scrollLeft=68;
            el.focus({preventScroll:true});
        }""")
        before = card.bounding_box()["y"]
        item.update(revision=2)
        expect(card.locator(".rt-num")).to_have_text("3 / 3")
        expect(turn).to_be_focused()
        expect(check).not_to_be_checked()
        expect(card.locator("details[open]")).to_have_count(1)
        assert abs(card.bounding_box()["y"] - before) < 2
        assert frame.locator(".rt-scroll").evaluate("el => el.scrollLeft") == 68
        card.evaluate("el => window.scrollTo(0, 0)")
        frame.locator(".rt-scroll").evaluate("el => el.scrollLeft=0")
        # The visible report days follow the chosen columns. Keep explicit picks
        # from dates with only VA, and unpicked images, across the filter.
        only_va = frame.locator('input[data-item="va1"]')
        only_va.uncheck()
        only_va.check()
        frame.get_by_role("button", name="顯示設定", exact=True).click()
        reports_only = frame.get_by_role("checkbox", name="只看有報告的日期")
        reports_only.check()
        expect(frame.locator(".rt-day")).to_have_count(2)
        expect(only_va).to_have_count(0)
        expect(frame.locator(".rt-export")).to_contain_text("含隱藏 1")
        expect(check).not_to_be_checked()
        reports_only.uncheck()
        expect(only_va).to_be_checked()
        expect(check).not_to_be_checked()
        frame.get_by_role("button", name="顯示設定", exact=True).click()
    finally:
        page.unroute(queue.url + "read", partial)

    # The local record is immediately usable while the separate review job runs.
    assert not queue.review_calls
    frame.get_by_role("button", name="事審記錄").click()
    modal = frame.locator(".rt-review-modal")
    expect(modal.locator(".rt-review-state")).to_contain_text("補查事審中")
    modal.locator("summary").click()
    expect(modal.locator("pre")).to_have_text("合成事審記錄")
    if preview:
        page.screenshot(path=preview / "ivi-reviews.png")
    queue.review_status.update(state="done", message="已更新", reviews=[{**cached, "status": "已核准"}])
    expect(modal.locator(".rt-review[open]")).to_contain_text("已核准")
    assert queue.review_calls[0] == ("reviews", SECOND)
    assert queue.review_calls[-1] == ("reviews_status", SECOND)
    modal.locator(".rt-close").click()
    queue.review_status.update(state="failed", message="連線中斷")
    frame.get_by_role("button", name="事審記錄").click()
    expect(modal.locator(".rt-review-state")).to_contain_text("連線中斷")
    expect(modal.locator(".rt-review")).to_contain_text("已核准")
    queue.review_status.update(state="loading", message="重新查詢")
    modal.get_by_role("button", name="重試").click()
    expect(modal.locator(".rt-review-state")).to_contain_text("重新查詢")
    modal.locator(".rt-close").click()


def expect_period(start, end, months, last):
    from playwright.sync_api import expect

    year, month = divmod(last.year * 12 + last.month - 1 - months, 12)
    first = date(year, month + 1, min(last.day, calendar.monthrange(year, month + 1)[1]))
    expect(start).to_have_value(first.isoformat())
    expect(end).to_have_value(last.isoformat())


def previous_injection(frame):
    return frame.locator('.tr-edges button[data-direction="before"][data-eye="OD"]')


def check_display_range(page, frame, preview=None):
    from playwright.sync_api import expect

    settings = frame.locator(".rt-settings")
    toggle = frame.get_by_role("button", name="顯示設定", exact=True)
    indicator = frame.locator(".rt-range-applied")
    start = settings.locator('input[aria-label="開始日期"]')
    end = settings.locator('input[aria-label="結束日期"]')
    last = date.fromisoformat(frame.locator(".rt-day").first.get_attribute("data-date"))
    chart = frame.get_by_role("tab", name="趨勢圖")
    timeline = frame.get_by_role("tab", name="影像時間軸")
    presets = frame.get_by_role("group", name="趨勢圖顯示區間")
    va = frame.locator('.tr-plot .tr-point[data-metric="VA"]')
    injections = frame.locator(".tr-plot .tr-ivi")
    expect(frame.locator(".rt-day")).to_have_count(2)
    expect(start).to_be_hidden()
    expect_period(start, end, 18, last)
    expect(indicator).to_contain_text(f"已篩選 {start.input_value()} 至 {end.input_value()}")
    toggle.click()
    expect(settings.get_by_role("button", name="近 18 個月")).to_have_attribute("aria-pressed", "true")
    if preview:
        page.screenshot(path=preview / "ivi-settings.png")
    toggle.click()
    export = frame.get_by_role("button", name="輸出研討報告", exact=True)
    expect(export).to_be_enabled()
    selected = frame.locator(".rt-export strong").text_content()
    chart.click()
    expect(frame.locator(".rt-export strong")).to_have_text(selected)
    export.click()
    proof = frame.locator(".r-proof")
    expect(proof.get_by_label("影像時間軸", exact=True)).to_be_checked()
    expect(proof.get_by_label("趨勢圖", exact=True)).to_be_checked()
    proof.get_by_role("button", name="關閉").click()
    expect(chart).to_have_attribute("aria-selected", "true")
    expect(indicator).to_be_visible()
    expect(start).to_be_hidden()
    expect(presets.get_by_role("button", name="18 個月")).to_have_attribute("aria-pressed", "true")
    expect(va).to_have_count(4)
    expect(injections).to_have_count(1)
    previous_injection(frame).click()  # A mouse still extends in one click on touch-capable devices.
    expect(injections).to_have_count(2)
    for title, months, count in (("3 年", 36, 1), ("5 年", 60, 2)):
        button = presets.get_by_role("button", name=title)
        button.click()
        expect_period(start, end, months, last)
        expect(va).to_have_count(6)
        expect(injections).to_have_count(count)
        timeline.click()
        expect(frame.locator(".rt-day")).to_have_count(2 + count)
        chart.click()
        expect(button).to_have_attribute("aria-pressed", "true")
    presets.get_by_role("button", name="全部", exact=True).click()
    expect(indicator).to_have_count(0)
    presets.get_by_role("button", name="18 個月").click()
    expect(va).to_have_count(4)
    expect(injections).to_have_count(1)
    toggle.click()
    expect(settings.get_by_role("button", name="近 18 個月")).to_have_attribute("aria-pressed", "true")
    settings.get_by_role("button", name="全部歷史").click()
    expect(indicator).to_have_count(0)
    settings.get_by_role("button", name="近 18 個月").click()
    toggle.click()
    indicator.get_by_role("button", name="清除日期篩選").click()
    expect(indicator).to_have_count(0)
    timeline.click()
    expect(start).to_have_value("")
    expect(end).to_have_value("")
    expect(frame.locator(".rt-day")).to_have_count(4)


def check_range_dialog(page, frame, queue, *, all_history=False):
    from playwright.sync_api import expect

    launch = frame.locator("#r-refresh")
    dialog = frame.locator("#r-range")
    start, end = dialog.locator("#r-range-start"), dialog.locator("#r-range-end")
    submit = dialog.locator("#r-range-submit")
    visible_start = frame.locator('#r-content input[aria-label="開始日期"]')
    visible_end = frame.locator('#r-content input[aria-label="結束日期"]')
    initial = visible_start.input_value(), visible_end.input_value()
    prior = queue.period

    def open_dialog():
        launch.click()
        expect(dialog).to_be_visible()
        if initial[0]:
            expect(start).to_have_value(initial[0])
            expect(end).to_have_value(initial[1])
        else:
            # An unfiltered view of all downloaded visits never implies a full-history crawl.
            expect_period(start, end, 18, date.fromisoformat(end.get_attribute("max")))
            expect(dialog.locator("#r-range-warning")).to_be_hidden()

    def preset(name, months):
        dialog.get_by_role("button", name=name, exact=True).click()
        expect_period(start, end, months, date.fromisoformat(end.get_attribute("max")))

    def unchanged():
        expect(visible_start).to_have_value(initial[0])
        expect(visible_end).to_have_value(initial[1])
        assert queue.period is prior

    expect(launch).to_have_text("依區間補抓")
    if not all_history:
        assert initial == ("", "")
    open_dialog()
    expect(submit).to_have_text("補抓並顯示")
    if all_history:
        assert initial == (prior["start"], prior["end"])
        dialog.get_by_role("button", name="全部歷史", exact=True).click()
        expect(start).to_have_value("")
        expect(end).to_have_value("")
    else:
        default_start, default_end = start.input_value(), end.input_value()
        preset("近 5 年", 60)
        dialog.locator("#r-range-cancel").click()
        expect(dialog).to_be_hidden()
        unchanged()
        open_dialog()
        start.fill(default_end)
        end.fill(default_start)
        expect(submit).to_be_disabled()
        expect(dialog.locator("#r-range-error")).to_contain_text("不能晚於")
        # Clearing a pair of dates by hand must not trigger a full-history request.
        start.fill("")
        end.fill("")
        expect(submit).to_be_disabled()
        expect(dialog.locator("#r-range-warning")).to_be_hidden()
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        unchanged()
        open_dialog()
        preset("近 18 個月", 18)
        assert (start.input_value(), end.input_value()) == (default_start, default_end)
        # Refused submissions keep the selected range in the editor for retry.
        start.fill(default_end)
        page.route(queue.url + "refresh", lambda route: route.fulfill(status=400, json={"error": "測試拒絕"}), times=1)
        submit.click()
        expect(dialog.locator("#r-range-error")).to_have_text("測試拒絕")
        expect(start).to_have_value(default_end)
        expect(submit).to_be_enabled()
        preset("近 3 年", 36)

    unchanged()
    expected = start.input_value(), end.input_value()
    with page.expect_response(queue.url + "refresh"):
        submit.click()
    expect(dialog).to_be_hidden()
    assert queue.period["mrn"] == FIRST
    assert (queue.period["start"], queue.period["end"]) == expected
    expect(visible_start).to_have_value(expected[0])
    expect(visible_end).to_have_value(expected[1])
    expect(frame.locator(".rt-range-applied")).to_have_count(0 if all_history else 1)


def check_background(page, frame, queue, preview):
    from playwright.sync_api import expect

    first, second = patient(frame, FIRST), patient(frame, SECOND)
    action = frame.locator("#r-queue-action")
    expect(first).to_contain_text("等候看診查詢完成")
    expect(second).to_contain_text("待更新")
    expect(frame.locator("#r-queue")).to_contain_text("0 / 2")
    assert queue.calls == [("start", None)]
    action.click()
    expect(action).to_have_text("繼續")
    expect(frame.locator("#r-today")).to_be_disabled()
    expect(first).to_contain_text("已暫停")
    # Re-entering requests the same cohort without implicitly resuming it.
    page.locator("#moduleFrame").evaluate("el => el.contentWindow.location.reload()")
    expect(action).to_have_text("繼續")
    expect(first).to_contain_text("已暫停")
    # The single-patient manual refresh publishes partial results without resuming the batch.
    frame.get_by_role("button", name="清除日期篩選").click()
    check_range_dialog(page, frame, queue)
    expect(frame.locator("#r-progress")).to_be_visible()
    expect(action).to_be_disabled()
    with page.expect_response(queue.url + "read") as local:
        queue.status.update(revision=1)
    assert local.value.request.post_data_json["mrn"] == FIRST
    assert queue.batch["paused"] and queue.status["active"]
    queue.status.update(active=False)
    expect(action).to_be_enabled()
    expect(frame.locator("#r-progress")).to_be_hidden()
    action.click()
    expect(action).to_have_text("暫停")
    assert queue.calls[1:] == [("pause", None), ("start", None), ("resume", None)]

    # An explicit range takes precedence even while a group is active.
    check_range_dialog(page, frame, queue, all_history=True)
    # The main OCR build schedules the selected patient's local images while downloads continue.
    with page.expect_response(queue.url + "capture") as captured:
        second.click()
    assert captured.value.ok and captured.value.request.post_data_json["mrn"] == SECOND
    assert not captured.value.request.post_data_json["manual"]
    queue.status["capture"] = {"mrn": SECOND, "revision": 0, "active": True, "count": 3, "total": 9,
                               "started_ms": int(time.time() * 1000) - 8000}
    expect(frame.locator("#r-capture")).to_contain_text("第 3 / 9 張")
    expect(frame.locator("#r-capture progress")).to_have_js_property("value", 2)
    clock = frame.locator("#r-capture .clinical-loading-elapsed")
    expect(clock).to_be_visible()
    assert int(clock.inner_text().split()[0]) >= 8
    queue.status.pop("capture")
    expect(clock).to_have_count(0)
    expect(second).to_contain_text("優先等候")
    assert queue.calls[-1] == ("select", SECOND)
    expect(frame.locator(".rt-day")).to_have_count(2)
    queue.status["yielding"] = False
    items = queue.batch["items"]
    items[FIRST].update(state="pending")
    queue.run(SECOND)
    expect(second).to_contain_text("優先更新")
    expect(second).to_contain_text("影像 14 張")
    if preview:
        page.screenshot(path=preview / "ivi-queue.png")
        frame.locator("#r-refresh").click()
        frame.locator("#r-range").get_by_role("button", name="近 3 年", exact=True).click()
        page.screenshot(path=preview / "ivi-range.png")
        frame.locator("#r-range-cancel").click()
    calls, reads, period = queue.calls.copy(), queue.reads.copy(), queue.period
    check_display_range(page, frame, preview)
    assert (queue.calls, queue.reads) == (calls, reads)
    assert queue.period is period
    with page.expect_response(queue.url + "queue"):
        frame.locator("#r-today").click()
    assert queue.calls[-1] == ("today", SECOND)
    check_progressive(page, frame, queue, preview)
    lookups = queue.review_calls.copy()

    # The current patient's newly committed revision must wait for an open editor.
    frame.locator(".rt-photo img").first.click()
    editor = frame.locator(".rt-image-modal")
    expect(editor.get_by_role("group", name="核對擷取資料")).to_be_visible()
    assert editor.evaluate("""el => el.querySelector('.rt-original').getBoundingClientRect().right <=
        el.querySelector('.clinical-capture-fields').getBoundingClientRect().left""")
    if preview:
        page.screenshot(path=preview / "ivi-capture.png")
    eye = editor.get_by_label("影像眼別", exact=True)
    eye.select_option("OU")
    before = queue.reads.copy()
    latest = frame.locator(".rt-day").first.get_attribute("data-date")
    updated = f"最近就診 {latest} · 已更新"
    items[SECOND].update(state="done", revision=3, message=updated)
    queue.batch.update(done=1, priority="")
    queue.run(FIRST)
    expect(second).to_contain_text("已完成")
    expect(second.locator(".r-stage")).to_have_text(f"最近就診 {latest}")
    expect(eye).to_have_value("OU")
    assert queue.reads == before
    with page.expect_response(queue.url + "read"), page.expect_response(queue.url + "save") as saved:
        editor.get_by_role("button", name="儲存核對", exact=True).click()
    assert saved.value.ok and saved.value.request.post_data_json["change"]["image_revision"]
    expect(frame.locator("#r-partial")).to_be_hidden()
    assert queue.reads == [*before, SECOND]
    assert queue.review_calls == lookups
    if preview:
        page.screenshot(path=preview / "ivi-progressive.png")

    # The other patient's completion should not redraw the current chart.
    chart = frame.get_by_role("tab", name="趨勢圖")
    chart.click()
    queue.status["cohort"] = "other"
    queue.status["prompt"] = {"mrn": FIRST, "id": "test", "options": [{"code": "A", "label": "測試"}]}
    expect(frame.locator("#r-access")).to_contain_text("另一份清單的病歷號 "+FIRST)
    frame.get_by_role("button", name="跳過此人").click()
    expect(frame.locator("#r-access")).to_be_hidden()
    assert queue.answer["code"] == "" and queue.answer["id"] == "test"
    items[FIRST].update(state="skipped")
    queue.status.update(active=False)
    queue.batch.update(done=2)
    expect(first).to_contain_text("已跳過")
    expect(frame.locator("#r-queue")).to_contain_text("2 / 2")
    expect(action).to_be_hidden()
    expect(chart).to_have_attribute("aria-selected", "true")
    expect(frame.locator("#r-patient")).to_contain_text(SECOND)
    assert queue.reads == [*before, SECOND]
    frame.get_by_role("tab", name="影像時間軸").click()


def check_startup(page, iframe, queue):
    from playwright.sync_api import expect

    frame = page.frame_locator("#moduleFrame")
    calls = queue.calls.copy()

    def reopen():
        with page.expect_response(queue.url + "status"):
            iframe.evaluate("el => el.contentWindow.location.reload()")
        expect(frame.locator(".rt-day")).to_have_count(2)

    # An existing cohort by itself does not authorize a download.
    for path, update in (("**/accounts/*/bootstrap", {"read_only": True}), (queue.url + "list", {"online": False})):
        def override(route, _request, values=update):
            response = route.fetch()
            route.fulfill(response=response, json={**response.json(), **values})

        page.route(path, override)
        reopen()
        expect(frame.locator("#r-refresh")).to_be_hidden()
        expect(frame.locator("#r-today")).to_be_hidden()
        expect(frame.locator("#r-queue")).to_be_hidden()
        if update.get("read_only"):
            expect(frame.locator("#r-handoff")).to_be_disabled()
            expect(frame.locator("#r-rows input[data-handoff-mrn]")).to_be_disabled()
            expect(frame.get_by_role("button", name="數據擷取", exact=True)).to_have_count(0)
        patient(frame, SECOND).click()
        page.unroute(path, override)
        assert queue.calls == calls

    # A failed first request can be retried without resending the patient list.
    def unavailable(route):
        route.fulfill(status=503, json={"error": "測試暫時無法下載"})

    page.route(queue.url + "queue", unavailable)
    reopen()
    expect(frame.locator("#r-alert")).to_contain_text("測試暫時無法下載")
    page.unroute(queue.url + "queue", unavailable)
    frame.get_by_role("button", name="重試", exact=True).click()
    expect(frame.locator("#r-queue")).to_contain_text("1 / 1")
    expect(frame.locator("#r-alert")).to_be_hidden()
    assert queue.calls == [*calls, ("start", None)]


def check_frame(page, key, selected, queue, preview=None):
    from playwright.sync_api import expect

    expect(page.locator("#toolWorkspaceLabel")).to_have_text("IVI 分析")
    expect(page.locator("#toolSelectionSummary .patient-chip")).to_have_count(len(selected))
    expect(page.locator("#toolSetupBody")).to_be_visible()
    expect(page.locator("#toolStart")).to_have_css("background-color", NAVY)
    check_navigation(page, "retina")
    queue.members = selected
    page.locator("#toolStart").click()
    iframe = page.locator("#moduleFrame")
    expect(iframe).to_be_visible()
    frame = page.frame_locator("#moduleFrame")
    expect(frame.locator("#r-header h1")).to_have_text("IVI 分析")
    picker = frame.locator("#r-patient")
    expect(picker).to_contain_text(selected[0])
    expect(frame.locator("#r-content .rt")).to_be_visible()
    expect(frame.get_by_role("button", name="數據擷取", exact=True)).to_be_visible()
    url = urlsplit(iframe.get_attribute("src"))
    query = parse_qs(url.query)
    assert url.path == "/tools" and query["module"] == ["retina"] and query["account"] == [key]
    assert query["cohort"] == [iframe.get_attribute("data-cohort")]
    assert frame.locator("#r-rows button").evaluate_all("rows => rows.map(row => row.dataset.patientMrn)") == selected
    expect(frame.locator("#r-refresh")).to_be_visible()
    expect(frame.locator("#r-today")).to_have_text("更新最近就診")
    expect(frame.locator("#r-today")).to_have_attribute("title", "優先更新最近一次眼科就診至今的醫囑影像與數值")
    expect(frame.locator("#r-import, #r-zip, #r-blank, #r-open")).to_have_count(0)
    if selected[0] == FIRST:
        expect(frame.locator(".rt-day")).to_have_count(0)
        expect(picker).to_contain_text("合成病人1")
        expect(picker.locator(".patient-age-young")).to_have_text("年齡 54 歲")
        expect(picker).to_contain_text("性別 女")
        # Use an isolated clipboard stub. Do not change the desktop clipboard.
        picker.evaluate("""() => {Object.defineProperty(navigator, 'clipboard', {configurable:true,
            value:{writeText:async text => {window.copiedMrn=text;}}});}""")
        copy = picker.get_by_role("button", name=f"複製病歷號 {FIRST}")
        copy.click()
        expect(picker.get_by_role("status")).to_have_text("已複製病歷號")
        assert picker.evaluate("() => window.copiedMrn") == FIRST
        expect(copy).to_be_focused()
        frame.locator("#r-search").fill("合成病人2")
        expect(frame.locator("#r-rows button")).to_have_count(1)
        frame.locator("#r-search").fill("")
        check_background(page, frame, queue, preview)
        calls = queue.calls.copy()
        frame.locator("#r-local").click()
        patient(frame, "DEMO3").click()
        expect(picker).to_contain_text("DEMO3")
        expect(picker).to_contain_text("年齡 未提供")
        expect(picker).to_contain_text("性別 未提供")
        expect(frame.locator("#r-refresh")).to_be_hidden()
        expect(frame.locator("#r-today")).to_be_hidden()
        assert queue.calls == calls
        frame.locator("#r-cohort").click()
        with page.expect_response(queue.url + "queue"):
            patient(frame, SECOND).click()
        expect(picker).to_contain_text("合成病人2")
        expect(picker).to_contain_text("年齡 68 歲")
        expect(picker).to_contain_text("性別 男")
        expect(frame.locator("#r-refresh")).to_be_visible()
        assert queue.calls == [*calls, ("select", SECOND)]  # Server decides whether today's images are stale.
    expect(frame.locator('.rt-column-head[data-eye="OD"]').first).to_be_visible()
    expect(frame.locator('.rt-column-head[data-eye="OS"]').first).to_be_visible()
    expect(frame.locator(".rt-day")).to_have_count(2)
    first = frame.locator(".rt-photo img").first
    first.scroll_into_view_if_needed()
    first.evaluate("img => img.decode()")
    assert first.evaluate("img => img.naturalWidth > 0")
    if selected[0] == FIRST:
        check_rail(page, frame, preview)
    return iframe


def check_layout(page, iframe, mode, preview):
    from playwright.sync_api import expect

    frame = page.frame_locator("#moduleFrame")
    # Match the pointer type to the viewport without replacing the live workspace.
    touch = page.context.new_cdp_session(page)
    sizes = []
    for width, height in ((1440, 900), (1280, 720), (1024, 768), (390, 844)):
        touch.send("Emulation.setTouchEmulationEnabled", {"enabled": width == 390})
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate("window.scrollTo(0, 0)")
        # Wait for the iframe's media-query change before reading its new viewport.
        expect(frame.locator("#r-toggle")).to_have_attribute("aria-expanded", str(width >= 1280).lower())
        check_navigation(page, "retina")
        expect(frame.locator("body")).to_have_css("background-color", CANVAS)
        if width >= 1280:
            check_current_patient(frame.locator('.patient-rail-row:has([aria-current="true"])'))
        box = iframe.evaluate("""node => {
            const r = node.getBoundingClientRect(), doc = node.contentDocument;
            const scroll = doc.querySelector('.rt-scroll');
            return {width: Math.round(r.width), height: Math.round(r.height),
                x: Math.round(r.x), y: Math.round(r.y),
                outerOverflow: document.documentElement.scrollWidth-window.innerWidth,
                innerOverflow: doc.documentElement.scrollWidth-node.clientWidth,
                timelineScroll: scroll.scrollWidth-scroll.clientWidth};
        }""")
        print(f"{mode} {width}x{height} {box}", flush=True)
        assert box["width"] >= min(width * .65, 640) and box["height"] > 230
        assert box["outerOverflow"] <= 1 and box["innerOverflow"] <= 1
        assert box["timelineScroll"] > 0
        if width >= 1280:
            assert frame.locator("#r-patients").bounding_box()["width"] <= (160 if mode == "bot" else 138)
            assert frame.locator(".rt-navigate").bounding_box()["width"] <= 134
            if width == 1440:
                # The narrower patient list and dates must benefit both OCT eyes.
                for side in ("OD", "OS"):
                    photo = frame.locator(f'.rt-exam[data-eye="{side}"] .rt-view').first
                    assert photo.bounding_box()["width"] >= 410
        # Narrow navigation flows above the frame and has fewer offline actions.
        sizes.append((box["x"], box["y"] if width > 780 else 0, box["width"], box["height"],
                      box["timelineScroll"]))
        if preview and width in {1440, 390}:
            page.screenshot(path=preview / f"ivi-{mode}-{width}.png", full_page=width == 390)
        if width == 390:
            frame.get_by_role("tab", name="趨勢圖").click()
            presets = frame.get_by_role("group", name="趨勢圖顯示區間")
            recent = presets.get_by_role("button", name="18 個月")
            recent.click()
            edge = previous_injection(frame)
            tip = frame.get_by_role("tooltip")
            expect(edge).to_be_visible()
            expect(tip).to_be_hidden()
            edge.tap()
            expect(tip).to_be_visible()
            for detail in ("OD", "區間前", "共 1 針", "IVI-V", "再點一下"):
                expect(tip).to_contain_text(detail)
            expect(tip).to_be_in_viewport(ratio=0.99)
            expect(recent).to_have_attribute("aria-pressed", "true")
            expect(frame.locator(".tr-plot .tr-ivi")).to_have_count(1)
            assert frame.locator(".rt-trends").evaluate("""el => el.scrollWidth <= el.clientWidth + 1 &&
                document.documentElement.scrollWidth <= innerWidth + 1""")
            if preview:
                page.screenshot(path=preview / f"ivi-{mode}-trend-{width}.png")
            frame.locator(".rt-range-applied span").tap()
            expect(tip).to_be_hidden()
            edge.tap()
            expect(tip).to_be_visible()
            expect(tip).to_be_in_viewport(ratio=0.99)
            expect(recent).to_have_attribute("aria-pressed", "true")
            edge.tap()
            expect(tip).to_be_hidden()
            expect(frame.locator(".tr-plot .tr-ivi")).to_have_count(2)
            expect(frame.locator('.tr-plot .tr-point[data-metric="VA"]')).to_have_count(6)
            frame.get_by_role("tab", name="影像時間軸").click()
            toggle = frame.locator(".rt-settings-toggle")
            toggle.click()
            settings = frame.locator(".rt-settings")
            expect(settings).to_be_visible()
            assert settings.evaluate("el => el.scrollWidth <= el.clientWidth + 1 && el.offsetWidth <= innerWidth")
            toggle.click()
            if mode == "bot":
                frame.locator("#r-refresh").click()
                dialog = frame.locator("#r-range")
                expect(dialog).to_be_visible()
                assert dialog.evaluate("d => d.scrollWidth <= d.clientWidth && d.offsetWidth <= innerWidth")
                dialog.locator("#r-range-close").click()
                expect(dialog).to_be_hidden()
            frame.locator("#r-name").click()
            expect(patient(frame, SECOND)).to_be_focused()
            patient(frame, SECOND).click()
            expect(frame.locator("#r-patients")).to_be_hidden()
            expect(frame.locator("#r-patient")).to_contain_text(SECOND)
    touch.detach()
    return sizes


def check_offline(page, origin, bundle, preview, bot_sizes):
    from playwright.sync_api import expect

    expect(page.locator("#toolWorkspaceLabel")).to_have_text("IVI 分析")
    expect(page.locator("#featureSidebar [data-tool]")).to_have_text("IVI 分析")
    expect(page.locator("#sidebarAccount, [data-page]")).to_have_count(0)
    iframe = page.locator("#moduleFrame")
    expect(iframe).to_have_attribute("src", "/tools?module=retina")
    frame = page.frame_locator("#moduleFrame")
    expect(frame.locator("#r-blank")).to_be_visible()
    check_navigation(page, "retina")
    expect(frame.locator("body")).to_have_css("background-color", CANVAS)
    expect(frame.locator("#r-open")).to_be_enabled()
    expect(frame.locator("#r-import")).to_be_enabled()
    expect(frame.locator("#r-queue")).to_be_hidden()
    assert page.url == origin + "/"
    expect(frame.locator("#r-refresh")).to_be_hidden()
    expect(frame.locator("#r-close")).to_be_hidden()
    with page.expect_file_chooser() as chooser:
        page.locator("#openArchive").click()
    chooser.value.set_files(bundle)
    picker = frame.locator("#r-patient")
    expect(picker).to_contain_text(FIRST)
    expect(frame.locator("#r-alert")).to_contain_text("按「數據擷取」")
    expect(page.locator("#toolSelectedCount")).to_have_text("2 位病人")
    picker.evaluate("""() => {Object.defineProperty(navigator, 'clipboard', {configurable:true, value:null});}""")
    picker.get_by_role("button", name=f"複製病歷號 {FIRST}").click()
    fallback = picker.get_by_role("textbox", name="病歷號，請手動複製")
    expect(fallback).to_have_value(FIRST)
    expect(fallback).to_be_focused()
    assert fallback.evaluate("el => el.readOnly && !el.selectionStart && el.selectionEnd===el.value.length")
    frame.locator("#r-toggle").click()
    page.locator("#toolEditSetup").click()
    expect(patient(frame, FIRST)).to_be_focused()
    patient(frame, SECOND).click()
    expect(fallback).to_have_count(0)
    expect(picker.get_by_role("button", name=f"複製病歷號 {SECOND}")).to_be_visible()
    expect(frame.locator(".rt-day")).to_have_count(2)
    # In standalone mode import and patient selection still leave extraction to an explicit action.
    expect(frame.locator('.rt-column-head[data-eye="OD"]')).to_have_count(0)
    with page.expect_response("**/analysis/retina/analyze") as extracted:
        frame.get_by_role("button", name="數據擷取", exact=True).click()
    assert extracted.value.ok and extracted.value.request.post_data_json["mrn"] == SECOND
    expect(frame.locator('.rt-column-head[data-eye="OD"]').first).to_be_visible()
    expect(frame.locator('.rt-column-head[data-eye="OS"]').first).to_be_visible()
    patient(frame, FIRST).click()
    expect(frame.locator('.rt-column-head[data-eye="OD"]')).to_have_count(0)
    patient(frame, SECOND).click()
    expect(frame.locator('.rt-column-head[data-eye="OD"]').first).to_be_visible()
    for name in ("趨勢圖", "影像時間軸"):
        tab = frame.get_by_role("tab", name=name, exact=True)
        tab.click()
        expect(tab).to_have_attribute("aria-selected", "true")
    expect(frame.locator(".rt-day").first).to_be_visible()
    expect(frame.locator("#r-refresh")).to_be_hidden()
    expect(frame.locator("#r-today")).to_be_hidden()
    expect(frame.locator("#r-patient-actions")).to_be_hidden()
    expect(frame.locator("#r-rows input[data-handoff-mrn]")).to_have_count(0)
    check_display_range(page, frame)
    frame.get_by_role("button", name="事審記錄").click()
    expect(frame.locator(".rt-review-modal")).to_be_visible()
    expect(frame.locator(".rt-review-state")).to_have_count(0)
    frame.locator(".rt-review-modal .rt-close").click()
    sizes = check_layout(page, iframe, "offline", preview)
    for actual, expected in zip(sizes, bot_sizes, strict=True):
        assert all(abs(a - b) < 4 for a, b in zip(actual, expected, strict=True)), (actual, expected)
    page.locator("#sidebarCollapse").click()
    expect(page.locator("#featureSidebar")).to_be_hidden()
    expect(picker).to_contain_text(SECOND)
    page.reload()
    expect(frame.locator(".rt-day")).to_have_count(2)
    expect(page.locator("#sidebarExpand")).to_be_visible()
    check_toggle_contrast(page.locator("#sidebarExpand"))
    page.locator("#sidebarExpand").click()
    check_navigation(page, "retina")
    page.locator("#exit").click()
    expect(page.locator("body")).to_have_text("IVI 分析已結束。可以關閉此分頁。")


def browser_test(preview):
    from playwright.sync_api import expect, sync_playwright

    origin, token, key, viewer, offline_token, bundle = json.load(sys.stdin)
    assert all(urlsplit(url).hostname == "127.0.0.1" for url in (origin, viewer))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        try:
            context = browser.new_context(service_workers="block", has_touch=True,
                                          viewport={"width": 1440, "height": 900})
            errors = []

            def local_only(route):
                if route.request.url.startswith(origin + "/"):
                    route.continue_()
                else:
                    path = urlsplit(route.request.url)
                    errors.append(f"unexpected external resource {path.hostname}:{path.port} {path.path}")
                    route.abort()

            context.route("**/*", local_only)
            page = context.new_page()
            queue = SyntheticQueue(page)
            extractions = []
            auto = []
            page.on("request", lambda req: extractions.append(req.post_data_json["mrn"])
                    if req.url.endswith("/analysis/retina/analyze") else None)
            page.on("request", lambda req: auto.append(req.post_data_json["mrn"])
                    if req.url.endswith("/analysis/retina/capture") else None)
            page.set_default_timeout(8000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(origin + "/#" + token)
            # Open an existing selection through the advanced tools sidebar.
            expect(page.locator("#manualMembers input")).to_have_count(2)
            expect(page.locator('[data-tool="retina"]')).to_have_text("IVI 分析")
            expect(page.locator('[data-use-tool="retina"]')).to_have_text("IVI 分析")
            page.locator('[data-tool="retina"]').click()
            page.locator("#toolOpenSaved").click()
            page.locator("#toolSavedSets .saved-set-option").filter(has_text="合成清單").click()
            check_frame(page, key, [FIRST, SECOND], queue, preview)
            check_handoff(page, queue, preview)
            # Transfer a changed selection via the patient-list action bar.
            page.locator('[data-page="patients"]').click()
            page.locator("#manualMembers input").first.click()
            expect(page.locator("#manualMembers input")).to_have_count(1)
            page.locator('[data-use-tool="retina"]').click()
            iframe = check_frame(page, key, [SECOND], queue)
            check_startup(page, iframe, queue)
            sizes = check_layout(page, iframe, "bot", preview)
            # The review handoff must open the same viewer focused on the transferred patient.
            page.set_viewport_size({"width": 1440, "height": 900})
            page.locator('[data-page="patients"]').click()
            page.locator("#useTools").click()
            expect(page.locator("#toolWorkspaceLabel")).to_have_text("病歷檢閱")
            page.locator("#toolStart").click()
            page.locator(f'.review-handoff-check[data-mrn="{SECOND}"]').click()
            page.locator("#reviewHandoffSelected").click()
            page.locator("#handoffModule").select_option("retina")
            page.locator("#handoffOpen").click()
            expect(iframe).to_be_visible()
            query = parse_qs(urlsplit(iframe.get_attribute("src")).query)
            assert query["focus"] == [SECOND] and query["module"] == ["retina"]
            frame = page.frame_locator("#moduleFrame")
            expect(frame.locator("#r-patient")).to_contain_text(SECOND)
            expect(frame.locator(".rt-day")).to_have_count(2)
            expect(frame.locator("#r-queue")).to_contain_text("1 / 1")
            assert queue.calls[-1] == ("start", SECOND)
            calls = queue.calls.copy()
            # Exercise the actual HTTP/queue/store contract with the demo SDK, including
            # an already-finished re-entry. The connector must only be opened once.
            page.unroute(queue.url + "status")
            page.unroute(queue.url + "queue")
            page.unroute(queue.url + "reviews*")
            for attempt in range(2):
                with (page.expect_response(queue.url + "queue") as response,
                      page.expect_response(queue.url + "read") as local):
                    iframe.evaluate("el => el.contentWindow.location.reload()")
                assert response.value.ok
                assert response.value.request.post_data_json["mrn"] == SECOND
                expect(patient(frame, SECOND)).to_contain_text("已完成")
                expect(frame.locator(".rt-day")).to_have_count(2)
                if not attempt:
                    frame.get_by_role("button", name="事審記錄").click()
                    modal = frame.locator(".rt-review-modal")
                    expect(modal.locator(".rt-review-state")).to_contain_text("已更新")
                    modal.locator("summary").first.click()
                    expect(modal.locator("pre").first).to_contain_text("合成事審補查")
                    modal.locator(".rt-close").click()
                else:
                    assert any("合成事審補查" in record["text"] for record in local.value.json()["reviews"])
            page.locator('[data-page="tasks"]').click()
            page.locator("#showPerformance").click()
            expect(page.locator("#dataDialog")).to_be_visible()
            expect(page.locator("#dataTitle")).to_have_text("效能分析")
            expect(page.locator("#dataContent")).to_contain_text("共用資料直接命中")
            expect(page.locator("#dataContent")).to_contain_text("IVI 資料庫")
            assert SECOND not in page.locator("#dataContent").inner_text()
            expect(page.locator("#performancePeriod")).to_have_value("30")
            with page.expect_download() as received:
                page.locator("#performanceExport").click()
            assert received.value.suggested_filename.startswith("VGHKS-performance-")
            with ZipFile(received.value.path()) as exported:
                assert json.loads(exported.read("summary.json"))["days"] == 30
                assert set(exported.namelist()) == {"summary.json", "counts.csv", "timings.csv", "README.txt"}
                assert all(SECOND.encode() not in exported.read(name) for name in exported.namelist())
            page.goto("about:blank")
            page.route(queue.url + "queue", queue.command)
            page.route(queue.url + "reviews*", queue.reviews)
            lookups = queue.review_calls.copy()
            origin = viewer
            root = page.goto(origin + "/#" + offline_token)
            assert root.headers["x-frame-options"] == "DENY"
            assert "frame-ancestors 'none'" in root.headers["content-security-policy"]
            child = page.request.get(origin + "/tools?module=retina")
            assert child.headers["x-frame-options"] == "SAMEORIGIN"
            assert "frame-ancestors 'self'" in child.headers["content-security-policy"]
            for path in ("/bot.js", "/tools?module=cataract", "/tools?module=retina&account=" + key):
                assert page.request.get(origin + path).status == 404
            assert SECOND in auto and "DEMO3" not in auto
            main_captures = auto.copy()
            check_offline(page, origin, bundle, preview, sizes)
            assert auto == main_captures
            assert extractions == [SECOND]
            assert queue.calls == calls
            assert queue.review_calls == lookups
            assert not errors, errors
        finally:
            browser.close()
    print("PASS: IVI queue, progressive updates, reviews, access, draft safety, tool handoffs and offline import")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser-python", default=sys.executable)
    parser.add_argument("--preview-dir", type=Path)
    parser.add_argument("--browser", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.browser:
        return browser_test(args.preview_dir)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from vghks_sdk.models.review import ReviewCase, ReviewCaseRef

    from vghks_bot.bot import BotApplication
    from vghks_bot.bot_server import BotServer
    from vghks_bot.retina_download import demo
    from vghks_bot.retina_offline import Offline, ViewerHandler
    from vghks_bot.selftest_bot import BotSyntheticSDK
    from vghks_bot.server import LocalServer
    from vghks_bot.settings import Settings, today

    class SyntheticIviSDK(BotSyntheticSDK):
        def _review_rows(self):
            fields = {"ApplySeq": "9001", "PatNo": SECOND, "ApplyText": "Vabysmo OD 合成事審補查"}
            return [ReviewCase(ReviewCaseRef("9001"), today().isoformat(), SECOND, "合成病人2",
                               self.card, "70", "1", "sent", "done", fields)]

    def synthetic_eye(content, mime, **options):
        # demo._image writes a separate block range for the second page of each study.
        return {"status": "candidate", "eye": "OD" if content[-3] < 64 else "OS"}

    with (TemporaryDirectory() as tmp, patch("vghks_bot.retina_workbench.connect", side_effect=demo.connect) as connect,
          patch.object(demo, "_FIRST", today() - timedelta(days=28)), patch.object(demo, "_FOLLOWUP", today()),
          patch("vghks_bot.retina_vision.analyze", side_effect=synthetic_eye)):
        app = BotApplication(Settings(), Path(tmp) / "app", SyntheticIviSDK)
        try:
            key, bundle = prepare(app, Path(tmp) / "mock")
            offline = Offline(Path(tmp) / "offline")
            with BotServer(0, app) as server, LocalServer(0, offline) as viewer:
                viewer.RequestHandlerClass = ViewerHandler
                threads = [threading.Thread(target=s.serve_forever, args=(.05,), daemon=True)
                           for s in (server, viewer)]
                for thread in threads:
                    thread.start()
                try:
                    cmd = [args.browser_python, "-B", __file__, "--browser"]
                    if args.preview_dir:
                        cmd.extend(["--preview-dir", str(args.preview_dir)])
                    values = [server.origin, app.launch_token, key, viewer.origin, offline.launch_token, str(bundle)]
                    subprocess.run(cmd, check=True, input=json.dumps(values), text=True, timeout=80)
                    connect.assert_called_once()
                    assert offline.stopped.is_set()
                finally:
                    server.shutdown()
                    viewer.shutdown()
                    offline.retina.stop(wait=True)
                    for thread in threads:
                        thread.join(5)
        finally:
            app.close()


if __name__ == "__main__":
    main()
