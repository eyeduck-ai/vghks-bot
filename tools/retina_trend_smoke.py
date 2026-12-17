"""Run python tools/retina_trend_smoke.py with Playwright and Edge, using only synthetic data."""
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "vghks_bot" / "static"
OCT, COLOR, FAG = "Microsonography", "Fundus Color Photo Picture, eac", "FAG"


def _fixture(supports_cst):
    dates = []
    for day, va, exam, cst in [
        ("2023-12-29", "0.9", None, None),  # Outside the chosen period.
        ("2024-01-01", "0.5 c glasses", OCT, 312),
        ("2024-01-08", "0.7", None, None),
        ("2024-01-12", "CF", COLOR, None),
        ("2024-01-16", "HM", FAG, None),
        ("2024-01-21", "0.2", None, None),  # Folded in the timeline before opening.
        ("2024-01-29", "0.8", OCT, 287),
    ]:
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
    event = {"date": "2024-01-08", "eye": "OD", "id": "test-ivi", "drug": "E8",
             "billing": "E2", "sources": ["SOAP"], "warning": "請核對眼別"}
    other = {"date": "2024-01-08", "eye": "OS", "id": "other-ivi", "drug": "V", "sources": ["SOAP"]}
    return {"mrn": "DEMO", "start": "2024-01-01", "end": "2024-01-31", "dates": dates,
            "events": [event, other], "supports_cst": supports_cst}


def _open(page, supports_cst, fixture=None):
    page.set_content('<!doctype html><html lang="zh-Hant"><meta charset="utf-8">'
                     '<main><div id="r-content"></div></main></html>')
    for name in ("retina-shell.css", "retina.css", "retina-gallery.css", "clinical-time-window.css", "retina-trend.css"):
        page.add_style_tag(path=STATIC / name)
    for name in ("clinical-ui.js", "clinical-time-window.js", "retina-trend.js", "clinical-image-viewer.js",
                 "clinical-timeline.js", "retina.js"):
        page.add_script_tag(path=STATIC / name)
    page.evaluate("""data => {
        const canvas = document.createElement("canvas");
        const ctx = canvas.getContext("2d");
        for (const row of data.dates) for (const report of row.reports) {
            ctx.clearRect(0, 0, canvas.width, canvas.height);
            ctx.fillText(row.date, 8, 20);
            report.images[0].url = canvas.toDataURL();
        }
        RetinaTimeline.mount(document.querySelector("#r-content"), data);
    }""", fixture or _fixture(supports_cst))
    # Download boundaries in the source data must not hide older locally available visits.
    expect(page.locator('.rt-day[data-date="2023-12-29"]')).to_be_visible()
    expect(page.locator(".rt-range-applied")).to_have_count(0)
    settings = page.get_by_role("button", name="顯示設定", exact=True)
    settings.click()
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
    for date, value in (("01", "0.5"), ("08", "0.7"), ("29", "0.8")):
        point = plot.locator(f'.tr-point[data-metric="VA"][data-eye="OD"][data-date="2024-01-{date}"]')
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
    expect(dates).to_have_text("2025-02-28 – 2026-08-31")
    expect(pressed).to_have_text("18 個月")
    panel.get_by_label("顯示最近 6 個月").click()
    expect(pressed).to_have_text("6 個月")
    expect(dates).to_have_text("2026-02-28 – 2026-08-31")
    page.get_by_role("tab", name="影像時間軸").click()
    page.get_by_role("tab", name="趨勢圖").click()
    expect(dates).to_have_text("2026-02-28 – 2026-08-31")
    panel.get_by_label("顯示最近 12 個月").click()
    expect(pressed).to_have_text("12 個月")
    expect(dates).to_have_text("2025-08-31 – 2026-08-31")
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
            context = browser.new_context(offline=True, service_workers="block",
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
            _scales(page)
            _long_course(page)
            assert not failures, failures
        finally:
            browser.close()
    print("PASS: Snellen and logMAR axes, low vision labels, CST reference, eye filters, report and IVI navigation")


if __name__ == "__main__":
    main()
