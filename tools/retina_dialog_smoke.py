"""Run python tools/retina_dialog_smoke.py with Edge and Playwright.

Exercise the shipped viewer with synthetic OCT and Color reports, entirely offline.
"""
from __future__ import annotations

import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "vghks_bot" / "static"
EYES = ("OD", "OS", "OU", "", "OS", "OD", "OS")


def _mount(page, name="Microsonography", eyes=EYES, supports_cst=True):
    page.set_content('<!doctype html><html lang="zh-Hant"><meta charset="utf-8">'
                     '<main><div id="r-content"></div></main></html>')
    for stylesheet in ("palette.css", "retina-shell.css", "retina.css", "retina-gallery.css",
                       "clinical-time-window.css", "retina-trend.css"):
        page.add_style_tag(path=STATIC / stylesheet)
    for script in ("clinical-ui.js", "clinical-image-viewer.js", "clinical-timeline.js",
                   "clinical-time-window.js", "retina-trend.js", "retina.js"):
        page.add_script_tag(path=STATIC / script)
    page.evaluate("""({name, eyes, supports_cst}) => {
        const canvas = document.createElement("canvas");
        canvas.width = 1400;
        canvas.height = 720;
        const ctx = canvas.getContext("2d");
        const images = eyes.map((eye, index) => {
            const id = "scan-" + (index + 1);
            ctx.fillStyle = "#143729";
            ctx.fillRect(0, 0, canvas.width, canvas.height);
            ctx.fillStyle = "white";
            ctx.font = "40px sans-serif";
            ctx.fillText(id + " " + eye, 24, 120);
            return {id, eye, exam:name, url:canvas.toDataURL(), mime:"image/png", metrics:[]};
        });
        if (name === "Microsonography") {
            const cst = (eye,value,verified=false)=>({name:"CST", eye, value, verified, unit:"µm"});
            images[0].evidence = "影像標記 OD";
            images[0].metrics = [{...cst("OD","301"), evidence:"表格交點與中心格相符"}];
            images[0].ocr_metrics = [{...images[0].metrics[0],bbox:{x0:.1,y0:.2,x1:.25,y1:.3}}];
            if (supports_cst) {
                const sector = {...cst("OD", 282),name:"ParaNasal",bbox:{x0:.61,y0:.2,x1:.65,y1:.3}};
                images[0].metrics.push(sector);
                images[0].ocr_metrics.push(sector);
            }
            images[1].metrics = [cst("OS",281,true)];
            images[1].ocr_metrics = [cst("OS",298)];
            images[1].evidence = "CST 281";
            images[2].metrics = [cst("OD",302), cst("OS",314), cst("OU",990)];
            images[4].metrics = [cst("OS",299), cst("OD",699)];
            images[5].metrics = [cst("OD",301,true)];
        }
        const report = {id:"report", name, time:"09:37", images};
        const period = RetinaTimeline.recent();
        const data = {mrn:"DEMO", supports_cst, ...period, events:[],
                      dates:[{date:period.end, reports:[report], acuity:[]}]};
        window.scans = images;
        window.saved = [];
        RetinaTimeline.mount(document.querySelector("#r-content"), data, {
            save: change => new Promise(resolve => {
                window.saved.push(change);
                window.finishSave = () => {
                    const item = images.find(image => image.id === change.id);
                    item.eye = change.eye;
                    if ("cst" in change)
                        item.metrics = [{name:"CST", value:change.cst, eye:item.eye, unit:"µm", verified:true}];
                    resolve(data);
                };
            }),
            exportReport: selection => { window.chosen = selection; }
        });
    }""", {"name": name, "eyes": list(eyes), "supports_cst": supports_cst})


def _attachment(dialog, number, scope="all"):
    """The image, badge, checkbox and editor all refer to the same attachment."""
    eye = EYES[number - 1]
    visible = [i for i, side in enumerate(EYES, 1) if scope == "all" or side in (scope, "OU")]
    expect(dialog.locator(".rt-image-filter [aria-pressed=true]")).to_have_attribute("data-eye", scope)
    expect(dialog.locator(".rt-num")).to_have_text(f"{visible.index(number)+1} / {len(visible)}")
    expect(dialog.locator(".rt-image-eye")).to_have_attribute("data-eye", eye)
    expect(dialog.locator('select[aria-label="影像眼別"]')).to_have_value(eye)
    expect(dialog.locator('input[data-kind="images"]')).to_have_attribute("data-item", f"scan-{number}")
    image = dialog.locator(".rt-original img")
    image.evaluate("img => img.decode()")
    # decode() can resolve before load and ResizeObserver apply the retained zoom.
    expect(dialog.get_by_label("附件縮放百分比", exact=True)).to_be_enabled()
    assert image.evaluate("(img, i) => img.src === window.scans[i].url", number - 1), number


def _close(dialog):
    close = dialog.get_by_role("button", name="關閉", exact=True)
    expect(close).to_have_text("×")
    close.click()


def _toolbar(dialog):
    tools = dialog.locator(".rt-image-tools")
    expect(tools).to_be_visible()
    assert not re.search(r"判讀依據|影像標記 OD|表格交點|換張會捨棄|留白儲存|帶入候選值|原始大小|符合視窗",
                         dialog.inner_text())
    positions = tools.evaluate("""bar => {
        const r = bar.getBoundingClientRect();
        const controls = [...bar.querySelectorAll("select,input,button")]
            .map(el=>el.getBoundingClientRect()).filter(el=>el.width && el.height);
        const report = bar.querySelector('input[data-kind="images"]').getBoundingClientRect();
        return {top:Math.max(...controls.map(el=>el.top)), bottom:Math.min(...controls.map(el=>el.bottom)),
                rightGap:r.right-report.right, width:r.width};
    }""")
    assert positions["top"] < positions["bottom"], positions
    assert 0 <= positions["rightGap"] < positions["width"] * .15, positions
    assert dialog.evaluate("""d => {
        const v = d.querySelector(".rt-original").getBoundingClientRect();
        return v.height >= d.clientHeight*.72 && d.scrollWidth <= d.clientWidth+1;
    }""")


def _zoom(dialog):
    image = dialog.locator(".rt-original img")
    percent = dialog.get_by_label("附件縮放百分比", exact=True)
    expect(percent).to_be_enabled()
    for label, axis in (("最適寬度", "width"), ("最適高度", "height")):
        dialog.get_by_role("button", name=label, exact=True).click()
        assert image.evaluate("""(img,axis) => {
            const area = img.closest(".rt-original");
            const target = axis === "width" ? area.clientWidth : area.clientHeight;
            return Math.abs(img.getBoundingClientRect()[axis] - target) < 2;
        }""", axis), axis
    percent.fill("100%")
    percent.press("Enter")
    expect(percent).to_have_value("100%")
    expect(image).to_have_css("width", "1400px")
    dialog.get_by_role("button", name="縮小附件", exact=True).click()
    expect(percent).to_have_value("75%")
    expect(image).to_have_css("width", "1050px")
    dialog.get_by_role("button", name="放大附件", exact=True).click()
    expect(percent).to_have_value("100%")
    percent.fill("125")
    percent.press("Enter")
    expect(percent).to_have_value("125%")
    expect(image).to_have_css("width", "1750px")
    percent.fill("40")
    percent.press("Escape")
    expect(percent).to_have_value("125%")
    expect(dialog).to_be_visible()
    assert image.evaluate("""img => {
        const area = img.closest(".rt-original");
        if (area.scrollWidth <= area.clientWidth || area.scrollHeight <= area.clientHeight) return false;
        const frame = area.getBoundingClientRect();
        for (const end of [false,true]) {
            area.scrollLeft = end ? area.scrollWidth : 0;
            area.scrollTop = end ? area.scrollHeight : 0;
            const r = img.getBoundingClientRect();
            const x = end ? r.right - area.clientWidth : r.left;
            const y = end ? r.bottom - area.clientHeight : r.top;
            if (Math.abs(x-frame.left)>1 || Math.abs(y-frame.top)>1) return false;
        }
        return true;
    }""")


def _report_cst(page):
    dialog = page.locator("dialog.rt-image-modal[open]")
    cst = dialog.get_by_label("CST 核對值（µm）", exact=True)
    eye = dialog.get_by_label("影像眼別", exact=True)
    od = page.locator('.rt-exam[data-eye="OD"] .rt-report-cst')
    os = page.locator('.rt-exam[data-eye="OS"] .rt-report-cst')
    expect(od.locator(".rt-cst-reading strong")).to_have_text(["OD 301 µm", "OD 302 µm"])
    expect(os.locator(".rt-cst-reading strong")).to_have_text(["OS 281 µm", "OS 314 µm", "OS 299 µm"])
    assert page.locator(".rt-report").evaluate_all(
        "reports => reports.every(r => !r.textContent.includes('09:37'))")
    assert page.locator(".rt-photo").evaluate_all(
        "images => images.every(i => !i.textContent.includes('CST'))")
    for strip in (od, os):
        assert strip.evaluate("el => el.parentElement.firstElementChild === el")
    verified = od.locator('.rt-cst-reading[data-item="scan-6"]')
    candidate = os.locator('.rt-cst-reading[data-item="scan-5"]')
    expect(verified).to_have_attribute("data-verified", "true")
    expect(verified.locator(".rt-cst-warning")).to_have_count(0)
    expect(candidate).to_have_attribute("data-verified", "false")
    warning = candidate.locator(".rt-cst-warning")
    expect(warning).to_be_visible()
    expect(warning).to_contain_text("⚠")
    assert not re.search(r"候選|需核對|第\s*\d+\s*張", candidate.inner_text())
    for button, status in ((verified, "已核對"), (candidate, "候選")):
        for attribute in ("title", "aria-label"):
            description = "".join(button.get_attribute(attribute).split())
            assert status in description and "第3張" in description, description
        button.hover()
        expect(button).to_have_css("text-decoration-line", "none")
        expect(button.locator("strong")).to_have_css("text-decoration-line", "none")
    assert "共2張" in "".join(verified.get_attribute("title").split())
    verified.click()
    _attachment(dialog, 6, "OD")
    expect(cst).to_have_value("301")
    _close(dialog)
    warning.click()
    _attachment(dialog, 5, "OS")
    expect(cst).to_have_value("299")
    eye.select_option("OD")
    expect(cst).to_have_value("")  # Reject the conflicting OD candidate on an OS image.
    eye.select_option("OS")
    expect(cst).to_have_value("299")
    _close(dialog)
    os.locator('[data-item="scan-3"]').click()
    _attachment(dialog, 3, "OS")
    expect(cst).to_be_disabled()
    expect(cst).to_have_value("")
    dialog.locator(".rt-image-filter").get_by_text("OD", exact=True).click()
    _attachment(dialog, 3, "OD")
    expect(cst).to_be_disabled()
    expect(cst).to_have_value("")
    eye.select_option("OD")
    expect(cst).to_have_value("302")
    eye.select_option("OS")
    expect(cst).to_have_value("314")
    eye.select_option("OU")
    expect(cst).to_be_disabled()
    expect(cst).to_have_value("")
    _close(dialog)


def _sectors(page):
    page.locator(".rt-sector-link").first.click()
    dialog = page.locator("dialog.rt-image-modal[open]")
    nasal = dialog.get_by_label("內圈鼻側 核對值（µm）")
    temporal = dialog.get_by_label("內圈顳側 核對值（µm）")
    expect(dialog.locator(".rt-macula input")).to_have_count(9)
    expect(nasal).to_have_value("282")
    assert nasal.bounding_box()["x"] > temporal.bounding_box()["x"]
    marker = dialog.locator(".clinical-capture-mark")
    expect(marker).to_be_visible()
    assert marker.evaluate("el=>parseFloat(el.style.left)>50")
    dialog.locator("select").select_option("OS")
    expect(nasal).to_have_value("")
    assert nasal.bounding_box()["x"] < temporal.bounding_box()["x"]
    expect(marker).to_be_hidden()
    dialog.locator("select").select_option("OD")
    page.set_viewport_size({"width":390,"height":844})
    assert dialog.locator(".rt-macula").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    nasal.fill("10000")
    save = dialog.get_by_role("button", name="儲存核對", exact=True)
    save.click()
    expect(dialog.get_by_role("alert")).to_be_visible()
    nasal.fill("289")
    save.click()
    assert page.evaluate("window.saved[0].sectors") == {"ParaNasal": 289}
    page.evaluate("window.finishSave()")
    expect(dialog).to_have_count(0)
    page.set_viewport_size({"width":1366,"height":900})


def _without_cst(page):
    _mount(page, supports_cst=False)
    page.locator('.rt-exam[data-eye="OS"] .rt-view').click()
    dialog = page.locator("dialog.rt-image-modal[open]")
    _attachment(dialog, 2, "OS")
    expect(page.locator(".rt-report-cst,.rt-cst")).to_have_count(0)
    expect(dialog.locator("input[type=number]")).to_have_count(0)
    assert page.locator(".rt").evaluate("""el => !/CST/i.test(el.textContent) &&
        [...el.querySelectorAll("[title],[aria-label]")].every(n =>
            !/CST/i.test(n.title + n.getAttribute("aria-label")))""")
    dialog.locator("select").select_option("OD")
    dialog.get_by_role("button", name="儲存核對", exact=True).click()
    assert page.evaluate("window.saved") == [{"kind": "image", "id": "scan-2", "eye": "OD"}]
    page.evaluate("window.finishSave()")
    expect(dialog).to_have_count(0)
    assert page.evaluate("window.scans[1].metrics[0].value") == 281


def _verify(page):
    od = page.locator('.rt-exam[data-eye="OD"]')
    os = page.locator('.rt-exam[data-eye="OS"]')
    dialog = page.locator("dialog.rt-image-modal[open]")
    cst = dialog.get_by_label("CST 核對值（µm）", exact=True)
    save = dialog.get_by_role("button", name="儲存核對", exact=True)
    selected = dialog.locator('input[data-kind="images"]')
    filters = dialog.locator(".rt-image-filter")
    page.get_by_role("button", name="取消勾選", exact=True).click()
    od.locator(".rt-view").click()
    _attachment(dialog, 1, "OD")
    expect(dialog.locator(".rt-dot")).to_have_count(3)
    expect(selected).not_to_be_checked()
    expect(cst).to_have_value("301")
    _toolbar(dialog)
    marker = dialog.locator(".clinical-capture-mark")
    expect(marker).to_be_visible()
    assert dialog.evaluate("""d => {
        const image = d.querySelector(".rt-original").getBoundingClientRect();
        const fields = d.querySelector(".clinical-capture-fields").getBoundingClientRect();
        return image.right <= fields.left;
    }""")
    page.set_viewport_size({"width": 390, "height": 844})
    assert dialog.evaluate("""d => {
        const image = d.querySelector(".rt-original").getBoundingClientRect();
        const fields = d.querySelector(".clinical-capture-fields").getBoundingClientRect();
        return image.bottom <= fields.top && d.scrollWidth <= d.clientWidth + 1;
    }""")
    page.set_viewport_size({"width": 1366, "height": 900})
    _zoom(dialog)
    selected.check()
    dialog.locator("select").select_option("OS")
    expect(marker).to_be_hidden()
    expect(cst).to_have_value("")
    cst.fill("333")
    page.keyboard.press("ArrowRight")  # Editing a value must not navigate.
    expect(cst).to_have_value("333")
    filters.get_by_text("全部", exact=True).click()
    expect(cst).to_have_value("333")  # Same image, different scope.
    expect(dialog.locator(".rt-dot")).to_have_count(5)
    filters.get_by_text("OD", exact=True).click()
    dialog.locator(".rt-next").click()
    _attachment(dialog, 3, "OD")
    expect(cst).to_be_disabled()
    expect(cst).to_have_value("")
    page.keyboard.press("ArrowRight")
    _attachment(dialog, 6, "OD")
    cst.fill("399")
    filters.get_by_text("OS", exact=True).click()
    _attachment(dialog, 2, "OS")
    expect(cst).to_have_value("281")  # The verified value takes priority over OCR 298.
    expect(selected).not_to_be_checked()
    expect(dialog.get_by_label("附件縮放百分比", exact=True)).to_have_value("125%")
    expect(dialog.locator(".rt-original img")).to_have_css("width", "1750px")
    page.keyboard.press("ArrowRight")
    _attachment(dialog, 3, "OS")
    expect(cst).to_be_disabled()
    selected.check()
    filters.get_by_text("OD", exact=True).click()
    _attachment(dialog, 3, "OD")
    filters.get_by_text("全部", exact=True).click()
    _attachment(dialog, 3)
    expect(selected).to_be_checked()
    page.keyboard.press("ArrowRight")
    _attachment(dialog, 4)
    expect(cst).to_be_disabled()
    dialog.locator(".rt-dot").first.click()
    _attachment(dialog, 2)
    dialog.locator(".rt-prev").click()
    _attachment(dialog, 1)
    expect(cst).to_have_value("301")  # The unsaved edit on this image was not a verified value.
    expect(selected).to_be_checked()
    dialog.get_by_role("button", name="回到最適比例", exact=True).click()
    page.keyboard.press("ArrowLeft")
    _attachment(dialog, 7)
    assert dialog.locator(".rt-original").evaluate("""area =>
        area.scrollWidth <= area.clientWidth+1 && area.scrollHeight <= area.clientHeight+1""")
    expect(cst).to_have_value("")
    for invalid in ("0", "10000", "299.5"):
        cst.fill(invalid)
        save.click()
        expect(dialog.get_by_role("alert")).to_be_visible()
        assert page.evaluate("window.saved") == []
    cst.fill("327")
    save.click()
    dialog.locator(".rt-next").click()  # Block navigation during the pending save.
    filters.get_by_text("OD", exact=True).click()
    _attachment(dialog, 7)
    assert page.evaluate("window.saved") == [
        {"kind": "image", "id": "scan-7", "eye": "OS", "cst": 327}
    ]
    page.evaluate("window.finishSave()")
    expect(dialog).to_have_count(0)

    # Both columns show the same OU scan, but it must be selected/exported only once.
    expect(od.locator("input[data-kind=images]")).to_be_checked()
    os.locator(".rt-view").click()
    _attachment(dialog, 2, "OS")
    page.keyboard.press("End")
    _attachment(dialog, 7, "OS")
    expect(cst).to_have_value("327")
    _close(dialog)
    for cell, side in ((od, "OD"), (os, "OS")):
        cell.locator(".rt-next").click()
        expect(cell.locator(".rt-image-eye")).to_have_attribute("data-eye", "OU")
        expect(cell.locator('input[data-item="scan-3"]')).to_be_checked()
        cell.locator(".rt-view").click()
        _attachment(dialog, 3, side)
        _close(dialog)
    page.locator('.rt-exam[data-eye=""] .rt-view').click()
    _attachment(dialog, 4)
    _close(dialog)
    page.locator(".rt-export .rt-primary").click()
    page.wait_for_function("!!window.chosen")
    assert sorted(page.evaluate("window.chosen.images")) == ["scan-1", "scan-3"]


def _color(page):
    # This report has just one OD attachment, one unlabelled photo and no OS.
    page.set_viewport_size({"width": 360, "height": 800})
    _mount(page, name="Fundus Color Photo Picture, eac", eyes=("OD", ""))
    page.locator('.rt-column-head[data-eye="Color"]').click()
    page.locator('.rt-exam[data-eye="Color"] .rt-view').click()
    dialog = page.locator("dialog.rt-image-modal[open]")
    filters = dialog.locator(".rt-image-filter")
    expect(filters.get_by_text("全部", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(filters.get_by_text("OS", exact=True)).to_be_disabled()
    expect(dialog.locator(".rt-num")).to_have_text("1 / 2")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    dialog.locator(".rt-next").click()
    expect(dialog.locator(".rt-image-eye")).to_have_attribute("data-eye", "")
    filters.get_by_text("OD", exact=True).click()
    page.keyboard.press("ArrowRight")
    expect(dialog.locator(".rt-num")).to_have_text("1 / 1")
    expect(dialog.locator(".rt-image-eye")).to_have_attribute("data-eye", "OD")
    filters.get_by_text("全部", exact=True).click()
    page.keyboard.press("ArrowRight")
    expect(dialog.locator(".rt-num")).to_have_text("2 / 2")


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        try:
            context = browser.new_context(offline=True, service_workers="block",
                                          viewport={"width": 1366, "height": 900})
            failures = []

            def block(route):
                failures.append(route.request.resource_type)
                route.abort()

            context.route("**/*", block)
            page = context.new_page()
            page.set_default_timeout(5000)
            page.on("pageerror", lambda exc: failures.append(str(exc)))
            _mount(page)
            _report_cst(page)
            _verify(page)
            _mount(page)
            _sectors(page)
            _without_cst(page)
            _color(page)
            assert not failures, failures
        finally:
            browser.close()
    print("PASS: compact image toolbar, zoom and fit, CST prefill and validation, eye isolation, OU and lite")


if __name__ == "__main__":
    main()
