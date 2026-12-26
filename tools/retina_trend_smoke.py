"""Run python tools/retina_trend_smoke.py with Playwright and Edge, using only synthetic data."""
from datetime import date, timedelta
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "vghks_bot" / "static"
OCT, COLOR, FAG = "Microsonography", "Fundus Color Photo Picture, eac", "FAG"


def _dates(readings):
    dates = []
    for day, va, exam, cst in readings:
        acuity = [{"id": day + "-OD", "eye": "OD", "va": va, "vacc": ""}]
        if cst:
            acuity.append({"id": day + "-OS", "eye": "OS", "va": "0.4", "vacc": ""})
        reports = []
        if exam:
            metrics = [{"name": "CST", "eye": "OD", "value": cst, "unit": "µm",
                        "verified": cst == 287}] if cst else []
            item = {"id": day + "-scan", "eye": "OD", "mime": "image/png", "metrics": metrics}
            reports.append({"id": day + "-report", "name": exam, "images": [item]})
        dates.append({"date": day, "acuity": acuity, "reports": reports})
    return dates


def _fixture(supports_cst):
    dates = _dates([
        ("2023-12-29", "0.9", None, None),  # Outside the chosen period.
        ("2024-01-01", "0.5 c glasses", OCT, 312),
        ("2024-01-08", "0.7", None, None),
        ("2024-01-12", "CF", COLOR, None),
        ("2024-01-16", "HM", FAG, None),
        ("2024-01-21", "0.2", None, None),  # Folded in the timeline before opening.
        ("2024-01-29", "0.8", OCT, 287),
    ])
    event = {"date": "2024-01-08", "eye": "OD", "id": "test-ivi", "drug": "E8",
             "billing": "E2", "sources": ["SOAP"], "warning": "請核對眼別"}
    other = {"date": "2024-01-08", "eye": "OS", "id": "other-ivi", "drug": "V", "sources": ["SOAP"]}
    return {"mrn": "DEMO", "start": "2024-01-01", "end": "2024-01-31", "dates": dates,
            "events": [event, other], "supports_cst": supports_cst}


def _load(page):
    page.set_content('<!doctype html><html lang="zh-Hant"><meta charset="utf-8">'
                     '<main><div id="r-content"></div></main></html>')
    for name in ("palette.css", "retina-shell.css", "retina.css", "retina-gallery.css",
                 "clinical-time-window.css", "retina-trend.css"):
        page.add_style_tag(path=STATIC / name)
    for name in ("clinical-ui.js", "clinical-image-viewer.js", "clinical-timeline.js",
                 "clinical-time-window.js", "retina-trend.js", "retina.js"):
        page.add_script_tag(path=STATIC / name)


def _mount(page, fixture):
    page.evaluate("""data => {
        const canvas = document.createElement("canvas");
        const ctx = canvas.getContext("2d");
        for (const row of data.dates) for (const report of row.reports) {
            ctx.clearRect(0, 0, canvas.width, canvas.height);
            ctx.fillText(row.date, 8, 20);
            report.images[0].url = canvas.toDataURL();
        }
        window.caseView = data;
        window.timeline = RetinaTimeline.mount(document.querySelector("#r-content"), data,
            {exportReport:async pick=>{window.picked=pick;}});
    }""", fixture)


def _open(page, supports_cst, fixture=None):
    _load(page)
    _mount(page, fixture or _fixture(supports_cst))
    settings = page.get_by_role("button", name="顯示設定", exact=True)
    settings.click()
    page.get_by_role("button", name="全部歷史", exact=True).click()
    expect(page.locator('.rt-day[data-date="2023-12-29"]')).to_be_visible()
    expect(page.locator(".rt-range-applied")).to_have_count(0)
    page.get_by_label("開始日期", exact=True).fill("2024-01-01")
    page.get_by_label("結束日期", exact=True).fill("2024-01-31")
    settings.click()
    page.locator('.rt-day[data-date="2024-01-21"] .rt-fold-date').click()
    first = page.get_by_role("tab", name="影像時間軸")
    second = page.get_by_role("tab", name="趨勢圖")
    expect(first).to_have_attribute("aria-selected", "true")
    page.locator('.rt-photo input[data-item="2024-01-01-scan"]').uncheck()
    first.press("ArrowRight")
    expect(second).to_be_focused()
    expect(second).to_have_attribute("aria-selected", "true")
    expect(page.locator(".rt-timeline")).to_be_hidden()
    expect(page.locator("dialog[open]")).to_have_count(0)
    panel = page.get_by_role("tabpanel", name="趨勢圖")
    expect(panel).to_be_visible()
    return panel


def _ranges(page):
    page.set_viewport_size({"width": 390, "height": 844})
    _load(page)
    recent, three, five = page.evaluate("[18,36,60].map(n=>RetinaTimeline.recent(n))")
    start, end = recent["start"], recent["end"]
    before = (date.fromisoformat(start) - timedelta(days=1)).isoformat()
    oldest = (date.fromisoformat(five["start"]) - timedelta(days=1)).isoformat()
    events = [{"id": day, "date": day, "eye": eye, "drug": drug} for day, eye, drug in [
        (oldest, "", "L"), (five["start"], "OU", "V"), (three["start"], "OD", "L"),
        (before, "OD", "E2"), (start, "OD", "V"), (end, "OS", "E8"),
    ]]
    days = [event["date"] for event in events]
    events[3]["warning"] = "請核對眼別"
    events.append({"id": "excluded", "date": before, "eye": "OD", "drug": "V", "excluded": True})
    _mount(page, {"mrn": "RANGES", "start": oldest, "end": end, "events": events,
                  "dates": _dates((day, "0.8", OCT, 287) for day in days)})
    expect(page.locator(".rt-day")).to_have_count(2)
    page.get_by_role("tab", name="趨勢圖").click()
    chart = page.get_by_role("tabpanel", name="趨勢圖")
    shortcuts = chart.get_by_role("group", name="趨勢圖顯示區間")
    zoom = chart.get_by_role("group", name="趨勢圖縮放區間")
    full = zoom.get_by_title("顯示完整期間")
    plot = chart.locator(".tr-plot")
    edges = chart.locator(".tr-edges")
    prev = edges.locator('button[data-direction="before"][data-eye="OD"]')
    following = edges.locator('button[data-direction="after"][data-eye="OS"]')
    tip = page.get_by_role("tooltip")

    def check_tip(*parts):
        expect(tip).to_be_visible()
        for part in parts:
            expect(tip).to_contain_text(part)
        expect(tip).to_be_in_viewport(ratio=0.99)

    def check_period(label, period, n):
        expect(shortcuts.locator('[aria-pressed="true"]')).to_have_text(label)
        assert page.evaluate("timeline.getRange()") == period
        for selector in ('.tr-point[data-metric="VA"][data-eye="OD"]', '.tr-point[data-metric="CST"]',
                         ".tr-exam", ".tr-ivi"):
            assert plot.locator(selector).evaluate_all("ns=>ns.map(n=>n.dataset.date)") == days[-n:]

    check_period("18 個月", recent, 2)
    expect(chart.get_by_role("group", name="區間外另有 IVI")).to_be_visible()
    expect(edges.locator("button")).to_have_count(3)
    left = edges.locator('button[data-eye="OS"]')
    unknown = edges.locator('button[data-eye="unknown"]')
    for button, eye in ((prev, "OD"), (left, "OS"), (unknown, "?")):
        expect(button).to_contain_text(eye)
        expect(button.locator("svg").first).to_be_visible()
        assert button.bounding_box()["width"] < 85
    expect(prev).to_contain_text("⚠")
    expect(edges).not_to_contain_text(before, use_inner_text=True)
    expect(tip).to_be_hidden()
    prev.hover()
    check_tip("OD", "區間前", "共 3 針", "前次", before, "IVI-E2")
    left.hover()
    check_tip("OS", "共 1 針", five["start"], "IVI-V")
    unknown.hover()
    check_tip("待核對", "共 1 筆", oldest, "IVI-L")
    shortcuts.hover()
    expect(tip).to_be_hidden()
    prev.press("Tab")
    expect(left).to_be_focused()
    check_tip("OS", five["start"])
    page.keyboard.press("Escape")
    expect(tip).to_be_hidden()
    expect(left).to_be_focused()
    page.keyboard.press("Shift+Tab")
    check_tip("OD", before)
    eyes = page.locator(".rt-eyes")
    eyes.get_by_text("OD", exact=True).focus()
    expect(tip).to_be_hidden()
    eyes.get_by_text("OD", exact=True).click()
    expect(edges.locator("button")).to_have_count(1)
    prev.hover()
    check_tip("OD", "共 3 針")
    eyes.get_by_text("OU", exact=True).click()
    chart.get_by_title("放大時間軸").click()
    expect(full).to_be_enabled()
    assert page.evaluate("timeline.getRange()") == recent
    for label, period, count in (("3 年", three, 4), ("5 年", five, 5),
                                 ("全部", {"start": "", "end": ""}, 6), ("18 個月", recent, 2)):
        shortcuts.get_by_role("button", name=label, exact=True).click()
        check_period(label, period, count)
        expect(full).to_be_disabled()
        expect(full).to_have_attribute("aria-pressed", "true")
        if label == "全部":
            expect(edges).to_be_hidden()

    # Both edges must work even without any points or a selected date in the custom interval.
    inner_start = (date.fromisoformat(start) + timedelta(days=1)).isoformat()
    inner_end = (date.fromisoformat(end) - timedelta(days=1)).isoformat()
    page.evaluate("([a,b])=>timeline.setRange(a,b)", [inner_start, inner_end])
    expect(chart.locator(".rt-blank")).to_be_visible()
    expect(shortcuts.locator('[aria-pressed="true"]')).to_have_count(0)
    prev.hover()
    check_tip("OD", "區間前", "共 4 針", start)
    following.hover()
    check_tip("OS", "區間後", "共 1 針", "下次", end, "IVI-E8")
    assert following.bounding_box()["width"] < 85
    following.click()
    expect(chart.get_by_label("趨勢圖日期")).to_have_value(end)
    expect(following).to_have_count(0)
    prev.press("Enter")
    expect(chart.get_by_label("趨勢圖日期")).to_have_value(start)
    check_period("18 個月", recent, 2)
    # First tap previews an earlier injection. Only the second widens the date range.
    prev.tap()
    check_tip("OD", before, "再點一下延伸至前次")
    check_period("18 個月", recent, 2)
    prev.tap()
    expect(chart.get_by_label("趨勢圖日期")).to_have_value(before)
    shortcuts.get_by_role("button", name="18 個月", exact=True).click()
    check_period("18 個月", recent, 2)
    prev.click()
    expect(chart.get_by_label("趨勢圖日期")).to_have_value(before)
    page.get_by_role("tab", name="影像時間軸").click()
    expect(page.locator(".rt-day")).to_have_count(3)
    expect(page.locator(f'.rt-day[data-date="{before}"]')).to_be_visible()


def _verify(page):
    panel = _open(page, True)
    plot = panel.locator(".tr-plot")
    expect(panel.locator(".ctw-toolbar .ctw-measures label")).to_have_text(["VA", "CST"])
    expect(panel.locator(".ctw-toolbar .ctw-units button")).to_have_text(["Snellen", "logMAR"])
    expect(panel.locator(".ctw-legend")).to_contain_text("OD 右眼")
    assert panel.locator(".ctw-legend").bounding_box()["y"] < panel.locator(".tr-stage").bounding_box()["y"]
    assert panel.locator(".ctw-aside").bounding_box()["x"] > panel.locator(".ctw-chart").bounding_box()["x"]
    panel.get_by_label("上一個日期").click()
    expect(panel.get_by_label("趨勢圖日期")).to_have_value("2024-01-16")
    panel.get_by_label("下一個日期").click()
    expect(panel.get_by_label("趨勢圖日期")).to_have_value("2024-01-29")
    eyes = page.locator(".rt-eyes")
    va = plot.locator('.tr-point[data-metric="VA"]')
    expect(va).to_have_count(5)
    expect(plot.locator('[data-date="2024-01-21"],[data-date="2023-12-29"]')).to_have_count(0)
    expect(panel).not_to_contain_text("點檢查圖示開啟報告")
    expect(panel.locator(".tr-va-tick")).to_have_text(["1.0", "0.8", "0.6", "0.4", "0.2", "0.1", "0.05"])
    expect(panel.locator(".tr-va-level")).to_have_text(["CF", "HM", "LP"])
    for raw in ("CF", "HM"):
        expect(plot.locator(f'.tr-level[data-level="{raw}"]')).to_be_visible()
    expect(panel.locator(".tr-axis .tr-reference")).to_have_text("300")
    expect(plot.locator(".tr-reference")).to_have_css("stroke-width", "2px")
    expect(panel.locator(".tr-axis .tr-syringe")).to_be_visible()
    expect(plot.locator(".tr-ivi .tr-syringe")).to_have_count(2)
    eyes.get_by_text("OS", exact=True).click()
    expect(va).to_have_count(2)
    expect(plot.locator('.tr-point[data-eye="OD"]')).to_have_count(0)
    eyes.get_by_text("OD", exact=True).click()
    expect(va).to_have_count(3)
    expect(plot.locator('.tr-point[data-eye="OS"]')).to_have_count(0)
    positions = []
    for day, value in (("01", "0.5"), ("08", "0.7"), ("29", "0.8")):
        point = plot.locator(f'.tr-point[data-metric="VA"][data-eye="OD"][data-date="2024-01-{day}"]')
        expect(point).to_have_attribute("data-value", value)
        positions.append(point.evaluate(
            "node => {const r = node.getBoundingClientRect(); return r.left + r.width / 2}"))
    # Seven days, then twenty-one days. The points must not be equally spaced.
    a, b, c = positions
    assert a < b < c and abs((c - b) / (b - a) - 3) < 0.1, positions
    eyes.get_by_text("OU", exact=True).click()
    expect(va).to_have_count(5)
    for day, value, status in (("01", "312", "false"), ("29", "287", "true")):
        point = plot.locator(f'.tr-point[data-metric="CST"][data-eye="OD"][data-date="2024-01-{day}"]')
        expect(point).to_have_attribute("data-value", value)
        expect(point).to_have_attribute("data-verified", status)

    # CST points open their actual source image and leave the selected day intact.
    plot.locator('.tr-point[data-metric="CST"][data-value="312"]').click()
    viewer = page.locator("dialog.rt-image-modal[open]")
    expect(viewer.locator("input[data-kind=images]")).to_have_attribute("data-item", "2024-01-01-scan")
    viewer.get_by_role("button", name="關閉", exact=True).click()
    date = panel.get_by_label("趨勢圖日期")
    expect(date).to_have_value("2024-01-01")
    detail = panel.locator(".tr-detail")
    expect(detail.locator(".rt-cst-warning")).to_be_visible()
    expect(detail).not_to_contain_text("OCR 候選")
    expect(detail.locator("button").first).to_have_attribute("aria-label", "OD 312 µm · OCR 候選，需核對 · 開啟來源影像")
    page.keyboard.press("ArrowRight")
    expect(date).to_have_value("2024-01-08")
    for eye in ("OD", "OS"):
        marker = plot.locator(f'.tr-ivi[data-eye="{eye}"]')
        expect(marker.locator("rect")).to_have_css("fill", "rgb(255, 237, 170)")
        assert ("⚠" in marker.text_content()) == (eye == "OD")
        entry = detail.locator(".tr-ivi-detail").filter(has_text=eye)
        expect(entry).to_have_css("background-color", "rgb(255, 237, 170)")
    panel.get_by_role("checkbox", name="VA", exact=True).uncheck()
    expect(panel.locator(".tr-units")).to_be_hidden()
    expect(plot.locator(".tr-level")).to_have_count(0)
    expect(va).to_have_count(0)
    expect(plot.locator('.tr-point[data-metric="CST"]')).to_have_count(2)
    panel.get_by_role("checkbox", name="VA", exact=True).check()
    expect(panel.locator(".tr-units")).to_be_visible()
    expect(va).to_have_count(5)
    panel.get_by_title("放大時間軸").click()
    scroll = panel.locator(".tr-scroll")
    assert scroll.evaluate("node => node.scrollWidth > node.clientWidth")
    panel.get_by_title("顯示完整期間").click()
    assert scroll.evaluate("node => node.scrollWidth <= node.clientWidth + 1")

    # Color and FAG are folded by default, but remain reachable from the plot.
    for exam, day in (("OCT", "01"), ("Color", "12"), ("FAG", "16")):
        mark = plot.locator(f'.tr-exam[data-exam="{exam}"][data-date="2024-01-{day}"]')
        if exam == "FAG":
            mark.press("Enter")
        else:
            mark.click()
        viewer = page.locator("dialog.rt-image-modal[open]")
        expect(viewer.locator("input[data-kind=images]")).to_have_attribute(
            "data-item", f"2024-01-{day}-scan")
        viewer.get_by_role("button", name="關閉", exact=True).click()
    plot.locator('.tr-ivi[data-date="2024-01-08"][data-eye="OD"]').press("Enter")
    editor = page.get_by_role("dialog", name="核對 IVI 注射")
    expect(editor.locator("input[type=date]")).to_have_value("2024-01-08")
    expect(editor.locator('select[aria-label="實打藥物"]')).to_have_value("E8")
    editor.get_by_role("button", name="關閉", exact=True).click()
    panel.get_by_label("查看當日時間軸").click()
    expect(page.get_by_role("tabpanel", name="影像時間軸")).to_be_visible()
    expect(page.locator('.rt-day[data-date="2024-01-08"] .rt-fold-date')).to_be_focused()
    expect(page.locator('.rt-photo input[data-item="2024-01-01-scan"]')).not_to_be_checked()
    expect(page.locator(".rt-folded-day")).to_have_count(1)
    page.get_by_role("tab", name="趨勢圖").click()
    expect(date).to_have_value("2024-01-08")
    page.get_by_role("button", name="顯示設定", exact=True).click()
    page.get_by_label("開始日期", exact=True).fill("2024-01-10")
    page.get_by_label("開始日期", exact=True).press("Tab")
    expect(plot.locator(".tr-ivi")).to_have_count(0)
    page.get_by_role("tab", name="趨勢圖").press("Home")
    expect(page.locator('.rt-day[data-date="2024-01-08"]')).to_have_count(0)

    # The same input still includes measurements in the build without OCR.
    panel = _open(page, False)
    expect(panel.locator('.tr-point[data-metric="VA"]')).to_have_count(5)
    expect(panel.locator('[data-metric="CST"]')).to_have_count(0)
    expect(panel.locator(".tr-zones")).to_have_count(0)
    expect(panel).not_to_contain_text("CST")
    panel.get_by_role("checkbox", name="VA", exact=True).uncheck()
    expect(panel.locator(".tr-point")).to_have_count(0)
    expect(panel.locator(".tr-ivi")).to_have_count(2)
    panel.get_by_role("checkbox", name="VA", exact=True).check()
    panel.get_by_role("button", name="logMAR", exact=True).click()
    expect(panel.locator('.tr-point[data-value="0.30"]')).to_have_count(1)
    expect(plot.locator(".tr-reference")).to_have_count(0)
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_function("""() => {
        const node = document.querySelector('.rt-trends .tr-scroll');
        return node.clientWidth < 390 && node.scrollWidth <= node.clientWidth + 1;
    }""", timeout=3000)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    assert panel.locator(".ctw-aside").bounding_box()["y"] > panel.locator(".ctw-chart").bounding_box()["y"]


def _scales(page):
    view = _fixture(True)
    for row, raw in zip(view["dates"][1:], ("20/10", "6/6", "LP", "CF at 30 cm", "0.2", "0.05"), strict=True):
        row["acuity"][0]["va"] = raw
        if len(row["acuity"]) > 1:
            row["acuity"][1]["va"] = "0.4 ／ 0.5" if raw == "20/10" else "0"
            row["reports"][0]["images"][0]["metrics"][0]["value"] = 475
    panel = _open(page, True, view)
    ticks = panel.locator(".tr-va-tick")
    expect(ticks.first).to_have_text("2.0")
    expect(panel.locator('.tr-point[data-metric="VA"][data-eye="OS"]')).to_have_count(0)
    expect(panel.locator(".tr-raw")).to_have_count(2)
    expect(panel.locator(".tr-axis .tr-reference")).to_have_text("300")
    expect(panel.locator(".tr-plot .tr-reference")).to_have_count(1)
    assert ticks.evaluate_all("""nodes => nodes.every((n,i)=>!i ||
        n.getBBox().y>=nodes[i-1].getBBox().y+nodes[i-1].getBBox().height)""")
    # The first two readings are Snellen fractions. CF, LP and zero are not numbers on either axis.
    panel.get_by_role("button", name="logMAR", exact=True).click()
    expect(panel.locator(".tr-detail")).to_contain_text("1.30 logMAR")
    expect(panel.locator(".tr-detail")).to_contain_text("0.05")
    expect(panel.locator('.tr-point[data-metric="VA"]')).to_have_count(3)
    heights = []
    for value in ("-0.30", "0.00", "1.30"):
        marker = panel.locator(f'.tr-point[data-metric="VA"][data-value="{value}"]')
        heights.append(marker.evaluate("g => g.transform.baseVal.getItem(0).matrix.f"))
    assert heights[0] < heights[1] < heights[2], heights
    low = panel.locator('[data-level="LP"]')
    low.click()
    expect(panel.locator(".tr-detail")).to_contain_text("LP")
    expect(panel.locator(".tr-detail")).not_to_contain_text("logMAR")
    expect(panel.locator('[data-level="CF"]')).to_have_attribute(
        "aria-label", "2024-01-16　OD VA CF at 30 cm")
    panel.get_by_role("button", name="Snellen", exact=True).click()
    expect(panel.get_by_label("趨勢圖日期")).to_have_value("2024-01-12")
    panel.locator('.tr-point[data-metric="VA"][data-value="0.05"]').click()
    expect(panel.locator(".tr-detail")).to_contain_text("20/400")
    panel.get_by_role("checkbox", name="CST", exact=True).uncheck()
    expect(panel.locator(".tr-reference")).to_have_count(0)


def _thickness(page):
    zones = [ring+direction for ring in ("Para", "Peri")
             for direction in ("Superior", "Inferior", "Nasal", "Temporal")]
    view = _fixture(True)
    for row in (view["dates"][1], view["dates"][-1]):
        item = row["reports"][0]["images"][0]
        item["exam"] = OCT
        # Equal values in different zones must remain distinct, with no
        # mixing of eyes, units or unrecognised data from the same file.
        item["metrics"] += [{"name": zone, "eye": "OD", "value": 287, "unit": "µm"} for zone in zones]
        item["metrics"] += [
            {"name": "ParaSuperior", "eye": "OD", "value": 287, "verified": True},
            {"name": "ParaSuperior", "eye": "OS", "value": 345},
            {"name": "ParaSuperior", "eye": "OD", "value": 456, "unit": "mm"},
            {"name": "PeriTemporal", "eye": "OD", "value": True},
            {"name": "unrecognised", "eye": "OD", "value": 122},
        ]
    # A visit without central thickness can still supply all eight sectors.
    view["dates"][-1]["reports"][0]["images"][0]["metrics"].pop(0)
    panel = _open(page, True, view)
    plot = panel.locator(".tr-plot")
    expect(panel.locator(".tr-zones input")).to_have_count(8)
    expect(panel.locator(".tr-zones input:checked")).to_have_count(0)
    expect(plot.locator('[data-metric="CST"]')).to_have_count(1)
    expect(plot.locator('[data-metric^="Para"],[data-metric^="Peri"]')).to_have_count(0)
    panel.get_by_role("checkbox", name="CST", exact=True).uncheck()
    for zone in zones:
        panel.locator(f'.tr-zones input[value="{zone}"]').check()
        expect(plot.locator(f'[data-metric="{zone}"]')).to_have_count(2)
    expect(plot.locator('[data-metric="ParaSuperior"][data-verified=true]')).to_have_count(2)
    expect(plot.locator('[data-metric="PeriTemporal"].tr-pending')).to_have_count(2)
    expect(plot.locator(".tr-reference")).to_have_count(0)
    expect(plot.locator(".tr-ivi")).to_have_count(2)
    expect(panel.locator(".tr-detail")).to_contain_text("外圈顳側")
    point = panel.locator('[data-metric="PeriTemporal"]').last
    point.hover()
    expect(panel.locator(".tr-tip")).to_contain_text("外圈顳側 287 µm")
    expect(panel.locator(".tr-tip")).not_to_contain_text("內圈上方")
    point.press("Enter")
    viewer = page.locator("dialog.rt-image-modal[open]")
    expect(viewer.locator("input[data-kind=images]")).to_have_attribute("data-item", "2024-01-29-scan")
    expect(viewer.locator(".rt-zone.is-active")).to_have_attribute("data-zone", "PeriTemporal")
    expect(viewer.locator(".rt-zone.is-active input")).to_have_value("287")
    viewer.get_by_role("button", name="關閉", exact=True).click()
    page.locator(".rt-eyes").get_by_text("OS", exact=True).click()
    expect(plot.locator('[data-metric^="Para"],[data-metric^="Peri"]')).to_have_count(0)
    page.locator(".rt-eyes").get_by_text("OU", exact=True).click()
    page.set_viewport_size({"width": 360, "height": 800})
    assert panel.evaluate("n=>n.scrollWidth<=n.clientWidth+1")
    page.get_by_role("tab", name="影像時間軸").click()
    page.get_by_role("button", name="輸出研討報告", exact=True).click()
    assert page.evaluate("window.picked.zones") == zones
    page.set_viewport_size({"width": 1400, "height": 960})


def _long_course(page):
    page.set_viewport_size({"width": 1320, "height": 840})
    view = _fixture(False)
    view["dates"].append({"date": "2026-08-31", "reports": [],
                          "acuity": [{"id": "latest", "eye": "OD", "va": "0.6", "vacc": ""}]})
    panel = _open(page, False, view)
    pressed = panel.locator('.ctw-controls [aria-pressed="true"]')
    expect(pressed).to_have_text("全期")
    page.get_by_role("button", name="顯示設定", exact=True).click()
    page.get_by_role("button", name="全部歷史", exact=True).click()
    page.get_by_role("button", name="顯示設定", exact=True).click()
    dates = panel.locator(".ctw-range")
    expect(pressed).to_have_text("全期")
    expect(dates).to_have_text("2023-12-29 – 2026-08-31")
    panel.get_by_label("顯示最近 18 個月").click()
    expect(dates).to_have_text("2025-02-28 – 2026-08-31")
    expect(pressed).to_have_text("18 個月")
    panel.get_by_label("顯示最近 6 個月").click()
    expect(pressed).to_have_text("6 個月")
    expect(dates).to_have_text("2026-02-28 – 2026-08-31")
    # A background update and returning from the timeline must preserve the local chart zoom.
    page.evaluate("""() => {
        const next = structuredClone(caseView);
        next.dates.at(-1).acuity[0].va = "0.77";
        timeline.update(next);
    }""")
    expect(panel.locator('.tr-point[data-date="2026-08-31"][data-metric="VA"]')).to_have_attribute("data-value", "0.77")
    expect(dates).to_have_text("2026-02-28 – 2026-08-31")
    page.get_by_role("tab", name="影像時間軸").click()
    page.get_by_role("tab", name="趨勢圖").click()
    expect(dates).to_have_text("2026-02-28 – 2026-08-31")
    panel.get_by_label("顯示最近 12 個月").click()
    expect(pressed).to_have_text("12 個月")
    expect(dates).to_have_text("2025-08-31 – 2026-08-31")
    assert page.evaluate("timeline.getRange()") == {"start": "", "end": ""}
    panel.get_by_title("顯示完整期間").click()
    expect(dates).to_have_text("2023-12-29 – 2026-08-31")
    panel.get_by_title("顯示最近 18 個月").click()
    panel.get_by_label("平移顯示區間").press("Home")
    expect(dates).to_contain_text("2023-12-29")
    expect(panel.locator(".ctw-selected")).to_be_visible()
    page.get_by_role("tab", name="影像時間軸").click()
    page.get_by_role("tab", name="趨勢圖").click()
    expect(dates).to_contain_text("2023-12-29")
    panel.get_by_label("趨勢圖日期").select_option("2026-08-31")
    expect(dates).to_have_text("2025-02-28 – 2026-08-31")
    expect(panel.locator(".ctw-selected.ctw-outside")).to_have_count(0)


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        try:
            context = browser.new_context(offline=True, service_workers="block", has_touch=True,
                                          viewport={"width": 1400, "height": 960})
            failures = []

            def block(route):
                failures.append(route.request.resource_type)
                route.abort()

            context.route("**/*", block)
            page = context.new_page()
            page.set_default_timeout(5000)
            page.on("pageerror", lambda error: failures.append(str(error)))
            _verify(page)
            _thickness(page)
            _scales(page)
            _ranges(page)
            _long_course(page)
            assert not failures, failures
        finally:
            browser.close()
    print("PASS: date filters, chart zoom and pan, touch and keyboard IVI navigation, "
          "Snellen and logMAR, CST, inner and outer zones, eye filters and reports")


if __name__ == "__main__":
    main()
