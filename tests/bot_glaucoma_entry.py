"""Real shell and account queue, synthetic SDK only. Use --browser-python for Playwright."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from bot_dialog_entry import click_backdrop

FIRST, SECOND = "00000001", "00000002"


def synthetic_capture(data, mime, kind, *, active):
    """Keep the real account, attachment and revision checks. Replace only local inference."""
    active()
    assert data and mime == "image/jpeg" and kind in ("vf", "oct")
    fields = [("RNFL", "µm", 82, 79), ("RNFL Superior", "µm", 85, 94),
              ("RNFL Inferior", "µm", 100, 100)] if kind == "oct" else [
        ("MD", "dB", -3.25), ("PSD", "dB", 2.44), ("VFI", "%", 92), ("Fovea", "dB", "Off")]
    return {"status": "ok", "page_count": 1, "original": [
        {"name": name, "eye": eye, "value": value, "unit": unit, "score": .95,
         "page": 1, "bbox": {"x0": .1, "x1": .3, "y0": .25, "y1": .38}}
        for name, unit, *values in fields for eye, value in zip(("OD", "OS"), values, strict=False)]}


def check_capture(find, screenshot):
    from playwright.sync_api import expect

    expect(find("#g-capture-status")).to_contain_text("16 / 16")
    expect(find('.g-cell[data-column=color] .g-capture-values')).to_have_count(0)
    vf = find(".g-cell[data-column=vf]").first
    vf.locator(".rt-cst-reading").filter(has_text="MD ").first.click()
    source = find("#g-source.clinical-capture")
    expect(source.locator(".clinical-capture-mark")).to_be_visible()
    assert source.locator(".clinical-capture-mark").evaluate("m=>m.style.left==='10%'")
    expect(source.get_by_label("OD MD")).to_have_value("-3.25")
    expect(source.get_by_label("OD Fovea")).to_have_value("Off")
    assert source.evaluate("""d=>d.querySelector('.rt-original').getBoundingClientRect().right <=
        d.querySelector('.clinical-capture-fields').getBoundingClientRect().left""")
    expect(source.locator(".g-capture-panel th").first).to_have_text("項目")
    source.get_by_label("OD MD").fill("-4.21")
    source.get_by_label("OD VFI").fill("110")
    source.get_by_text("儲存本頁").click()
    expect(source.locator(".g-capture-panel [role=status]")).to_contain_text("0 至 100")
    source.get_by_label("OD VFI").fill("97")
    source.get_by_label("OD Fovea").fill("100")
    source.get_by_text("儲存本頁").click()
    expect(source.locator(".g-capture-panel [role=status]")).to_contain_text("0 至 99")
    source.get_by_label("OD Fovea").fill("30")
    source.get_by_text("儲存本頁").click()
    expect(source.locator(".g-capture-panel [role=status]")).to_contain_text("已儲存")
    expect(source.locator(".g-capture-panel")).to_contain_text("原值 -3.25")
    screenshot("glaucoma-capture")
    find("#g-close").click()
    expect(vf.locator(".rt-cst-reading").filter(has_text="-4.21")).to_have_attribute("data-verified", "true")
    oct_cell = find(".g-cell[data-column=oct]").first
    differences = oct_cell.locator(".rt-cst-reading[data-difference]")
    expect(differences).to_have_count(3)
    oct_cell.get_by_role("button", name="OD−OS RNFL Superior -9 µm").press("Enter")
    expect(source.get_by_label("OD RNFL Superior")).to_be_focused()
    expect(source.locator("output[data-rnfl]")).to_have_text(["+3", "-9", "0"])
    field = source.get_by_label("OS RNFL Superior")
    for invalid in ("", "1.5", "0", "1000"):
        field.fill(invalid)
        expect(source.locator('output[data-rnfl="RNFL Superior"]')).to_have_text("—")
    field.fill("９０")
    expect(source.locator('output[data-rnfl="RNFL Superior"]')).to_have_text("-5")
    source.get_by_text("儲存本頁").click()
    expect(source.locator(".g-capture-panel [role=status]")).to_contain_text("已儲存")
    screenshot("glaucoma-rnfl")
    find("#g-close").click()
    expect(oct_cell.get_by_role("button", name="OD−OS RNFL Superior -5 µm")).to_have_attribute("data-verified", "true")
    find("#g-trend-tab").click()
    expect(find("#g-export")).to_be_enabled()
    expect(find('.gt-point[data-exam="Fovea"][data-value="30"]')).to_have_count(1)
    expect(find('.gt-state[data-exam="Fovea"]')).to_have_count(4)
    for eye in ("OD", "OS", "OD−OS"):
        expect(find(f'.gt-point[data-exam="RNFL"][data-eye="{eye}"]')).to_have_count(4)
    find('.gt-point[data-difference][data-exam="RNFL Superior"][data-value="-5"]').press("Enter")
    expect(source.get_by_label("OD RNFL Superior")).to_be_focused()
    expect(source.get_by_label("OS RNFL Superior")).to_have_value("90")
    find("#g-close").click()
    expect(find('.gt-point[data-exam="MD"]')).to_have_count(5)
    find('.gt-point[data-exam="MD"][data-value="-4.21"]').press("Enter")
    expect(source.get_by_label("OD MD")).to_have_value("-4.21")
    find("#g-close").click()
    find("#g-timeline-tab").click()


def fixture():
    import retina_demo as demo
    from vghks_sdk import models as m

    from vghks_bot.selftest_bot import BotSyntheticSDK
    from vghks_bot.settings import today

    def image(ref):
        asset = demo._image(ref)
        if int(ref.request_no) % 3 != 2:
            return asset
        # Keep the demo's single 8x8 JPEG block, framing VF as landscape then portrait.
        size = b"\x00\x04\x00\x08" if ref.uid == "1" else b"\x00\x08\x00\x04"
        return m.BinaryAsset(asset.content.replace(b"\x00\x08\x00\x08", size, 1), asset.media_type)

    class Synthetic(BotSyntheticSDK):
        def __init__(self, settings):
            super().__init__(settings)
            self.orders.get_order_history = self.order_list
            self.orders.get_pacs_study = demo._study
            self.orders.download_pacs_image = image

        def visits(self, mrn):
            self.context = mrn
            return [m.VisitCase(mrn, today()-timedelta(days=d), "O", str(i), "70", "眼科")
                    for i, d in enumerate([142, 110, 29, 2])]

        def soap(self, case):
            start = case.visit_date
            medication = m.SoapMedication("Cosopt Oph Sol 5ml", "1", "DROP", "OU", "BID", "28", "1",
                                          prescription_type="regular")
            periods = ()
            if case.case_no == "1":
                medication = m.SoapMedication("Azarga Eye Drops 5ml", "1", "DROP", "OD", "BID", "28", "1",
                                              prescription_type="chronic", chronic_period_index=0)
                periods = (m.SoapChronicPrescriptionPeriod(start, start+timedelta(days=83), 0),)
            text = "合成病歷 " + case.mrn + " / " + case.case_no
            items = [medication]
            if case.mrn == SECOND and case.case_no == "3":
                items.extend([
                    m.SoapMedication("IsoBIDE Tab 10mg", "", "TAB", "PO", "", "7", ""),
                    m.SoapMedication("Isosorbide Solution 70% 1ml", "", "ML", "PO", "", "7", ""),
                    m.SoapMedication("Anol Inj 20% 100ml(Mannitol)", "", "ML", "IV", "", "1", ""),
                ])
            return m.SoapRecord(case, (text,), objective=text, medications=tuple(items),
                                chronic_prescription_periods=periods, present_sections=("MEDICATIONS",))

        def numeric(self, case):
            i = int(case.case_no)
            tables = tuple(m.NumericTable(name, ("日期", "OD", "OS"), ((case.visit_date.isoformat(), od, os),))
                           for name, od, os in (("Va", ["0.5", "0.6", "0.8", "0.7"][i], "0.9"),
                                                ("IOP-pneumo", str(23 - 2*i), str(15 + i))))
            return m.NumericReport(case, tables)

        def order_list(self, mrn, filters, *, verified_cases):
            labels = ["Microsonography", "Visual field octopus (Hunphrey)", "Fundus Color Photo Picture, eac"]
            return [m.ClinicalOrder(mrn, c.case_no, "O", name, c.visit_date.isoformat(), c.visit_date.isoformat(),
                                    status="已執行", pacs_ref=m.PacsStudyRef(mrn, str(int(c.case_no)*3 + i)))
                    for c in verified_cases for i, name in enumerate(labels, 1)]
    return Synthetic


def check_vf(image, *, portrait=True):
    """The entire VF fills its card, including tall pages exceeding the viewport."""
    assert image.evaluate("""async (img,portrait)=>{
        await img.decode();
        const box=img.getBoundingClientRect(), photo=img.parentElement.getBoundingClientRect();
        return (img.naturalHeight>img.naturalWidth)===portrait &&
            Math.abs(box.width-photo.width)<1 && Math.abs(box.height-photo.height)<1 &&
            Math.abs(box.width-img.closest('.rt-photo,figure').getBoundingClientRect().width)<1 &&
            Math.abs(box.height-box.width*img.naturalHeight/img.naturalWidth)<1;
    }""", portrait)


def check_report(page, find, preview):
    """Select one VF file, pressure, and prescriptions. Reopen with no server or identity."""
    from playwright.sync_api import expect

    vf = find(".g-cell[data-column=vf]").first
    find("[data-fold=oct]").click()
    expect(find("[data-column=oct] .g-photo")).to_have_count(0)
    expect(find("[data-column=vf] .g-photo")).to_have_count(4)
    find("#g-restore").click()
    expect(find(".g-fold-report,.rt-fold-report")).to_have_count(0)
    expect(find("#g-restore")).to_be_disabled()
    last = find(".g-day").last
    last.locator(".rt-fold-date").click()
    expect(find("#g-expand")).to_have_text("展開所有報告")
    find("#g-expand").click()
    expect(find("#g-expand")).to_have_text("收合所有報告")
    expect(find(".g-sheets .g-photo")).to_have_count(18)
    last.locator(".rt-fold-date").click()
    expect(last.locator(".rt-pages")).to_have_count(3)
    expect(find("#g-expand")).to_have_text("展開所有報告")
    find("#g-expand").click()
    expect(find(".g-sheets .g-photo")).to_have_count(24)
    find("#g-expand").click()
    expect(find(".g-photo")).to_have_count(12)
    expect(vf.locator(".g-pager")).to_contain_text("2 / 2")
    find("#g-clear").click()
    expect(find("#g-export")).to_be_disabled()
    find(".rt-head-viewport .rt-column").nth(1).locator("input").check()
    expect(find("#g-count")).to_have_text("已選 8 項")
    find("#g-clear").click()
    vf.locator(".g-image-pick input").check()
    assert vf.locator(".g-report-pick input").evaluate("node=>node.indeterminate")
    vf.locator(".g-expand-report").click()
    expect(vf.locator(".g-sheets .g-photo")).to_have_count(2)
    check_vf(vf.locator(".g-sheets .g-photo img").last)
    expect(vf.locator(".g-sheets input").first).not_to_be_checked()
    expect(vf.locator(".g-sheets input").last).to_be_checked()
    vf.locator(".g-sheets input").first.check()
    expect(vf.locator(".g-report-pick input")).to_be_checked()
    vf.locator(".g-sheets input").first.uncheck()
    vf.locator(".g-expand-report").click()
    expect(vf.locator(".g-pager")).to_contain_text("2 / 2")
    expect(vf.locator(".g-image-pick input")).to_be_checked()
    find("[data-fold=vf]").click()
    expect(find("#g-count")).to_contain_text("含隱藏 1")
    find(".g-value input").first.check()
    find(".g-meds input").last.check()
    find(".g-meds input").first.check()
    expect(find("#g-count")).to_contain_text("已選 4 項")
    first = find(".g-day").first.get_attribute("data-date")
    find("#g-trend-tab").click()
    expect(find("#g-count")).to_contain_text("已選 4 項")
    find("#g-export").click()
    proof = find(".r-proof")
    expect(proof.locator("summary")).to_contain_text("含隱藏 1")
    expect(proof).to_contain_text("4 筆待核對")
    for view in ("影像時間軸", "趨勢圖"):
        expect(proof.get_by_label(view, exact=True)).to_be_checked()
    dates = proof.get_by_label("另外列出實際日期")
    expect(dates).to_be_checked()
    dates.uncheck()
    proof.get_by_text("遮蔽影像", exact=True).click()
    expect(proof.locator("p[role=status]")).to_contain_text("拖曳")
    with page.expect_download() as result:
        proof.get_by_text("下載單檔網頁").click()
    download = result.value
    assert download.suggested_filename == "Glaucoma-course.html"
    with TemporaryDirectory() as temp:
        path = Path(temp) / "report.html"
        download.save_as(path)
        html = path.read_text(encoding="utf-8")
        assert html.count("data:image/jpeg;base64,") == 1
        assert all(s not in html for s in [first, "合成病歷", "/analysis/asset", "合成病人", "report_id="])
        report = page.context.browser.new_page(service_workers="block")
        errors = []
        report.on("pageerror", lambda exc: errors.append(str(exc)))
        report.route("http**://**/*", lambda route: (errors.append("network"), route.abort()))
        try:
            report.goto(path.as_uri())
            expect(report.locator("body")).to_have_css("background-color", "rgb(241, 243, 245)")
            expect(report.locator(".paper-tabs [aria-selected=true]")).to_have_css(
                "background-color", "rgb(38, 56, 80)")
            expect(report.locator("article")).to_have_count(2)
            expect(report.locator("figure img")).to_have_count(1)
            expect(report.locator("figure figcaption")).to_contain_text("VF")
            readings = report.locator(".paper-metrics button")
            expect(readings).to_have_count(4)
            expect(readings.last).to_have_text("OD Fovea Off · 待核對")
            readings.last.click()
            expect(report.locator("dialog img")).to_be_visible()
            report.keyboard.press("Escape")
            check_vf(report.locator("figure img"))
            expect(report.locator(".paper-pan")).to_be_hidden()
            selected = report.locator("#course").evaluate("node=>JSON.parse(node.textContent)")
            assert len(selected["medications"]) == 2
            assert sum(len(day["measurements"]) for day in selected["dates"]) == 1
            assert all("visit_id" not in med and "name" not in med for med in selected["medications"])
            source, = [r for day in selected["dates"] for r in day["reports"]]
            values = source["images"][0]["capture"]["metrics"]
            assert [m["value"] for m in values] == [-3.25, 2.44, 92, "Off"]
            assert all(set(m) == {"name", "eye", "value", "unit", "verified", "page"}
                       and not m["verified"] and m["page"] == 1 for m in values)
            report.get_by_text("趨勢圖", exact=True).click()
            expect(report.locator(".gt-point")).to_have_count(4)
            expect(report.locator(".gt-state")).to_have_text("Off")
            report.locator(".gt-state").press("Enter")
            expect(report.locator("dialog img")).to_be_visible()
            report.keyboard.press("Escape")
            expect(report.locator(".gt-rx")).to_have_count(2)
            expect(report.locator(".gt-report")).to_have_count(1)
            expect(report.locator(".ctw-range")).to_contain_text("週")
            assert "2000-" not in report.locator("body").inner_text()
            report.locator(".gt-report").click()
            expect(report.locator("dialog")).to_be_visible()
            assert report.locator("dialog img").evaluate("async img=>{await img.decode();return img.naturalWidth>0}")
            report.keyboard.press("Escape")
            if preview:
                report.screenshot(path=preview / "glaucoma-report.png")
            assert not errors, errors
        finally:
            report.close()
    find("#g-timeline-tab").click()
    find("[data-fold=vf]").click()
    vf.locator(".g-report-pick input").check()
    check_single_reports(page, find)
    check_rnfl_report(page, find)
    find("#g-all").click()
    expect(find("#g-count")).to_have_text("已選 44 項")


def check_rnfl_report(page, find):
    """One selected attachment. Rebuild signed differences offline only for paired eyes."""
    from playwright.sync_api import expect

    find("#g-clear").click()
    oct_cell = find(".g-cell[data-column=oct]").first
    oct_cell.locator(".rt-dot").first.click()
    oct_cell.locator(".g-image-pick input").check()
    report = page.context.browser.new_page(offline=True, service_workers="block")
    try:
        for eye in ("OU", "OS"):
            find(f'#g-toolbar [data-eye="{eye}"]').click()
            find("#g-export").click()
            with page.expect_download() as result:
                find(".r-proof").get_by_text("下載單檔網頁").click()
            with TemporaryDirectory() as temp:
                path = Path(temp) / "rnfl.html"
                result.value.save_as(path)
                report.goto(path.as_uri())
                data = report.locator("#course").evaluate("node=>JSON.parse(node.textContent)")
                source, = [file for day in data["dates"] for r in day["reports"] for file in r["images"]]
                metrics = source["capture"]["metrics"]
                assert len(metrics) == (6 if eye == "OU" else 3)
                assert all(m["verified"] and m["eye"] in ("OD", "OS") for m in metrics)
                differences = report.locator(".paper-metrics button[data-difference]")
                if eye == "OS":
                    assert all(m["eye"] == "OS" for m in metrics)
                    expect(differences).to_have_count(0)
                    report.get_by_text("趨勢圖", exact=True).click()
                    expect(report.locator(".gt-point")).to_have_count(3)
                    expect(report.locator(".gt-point[data-difference]")).to_have_count(0)
                    continue
                expect(differences).to_have_text([f"OD−OS RNFL{label} µm · 已核對"
                                                  for label in (" +3", " Superior -5", " Inferior 0")])
                differences.last.press("Enter")
                expect(report.locator("dialog img")).to_be_visible()
                report.keyboard.press("Escape")
                report.get_by_text("趨勢圖", exact=True).click()
                expect(report.locator(".gt-point[data-difference]")).to_have_count(3)
                report.locator('.gt-point[data-difference][data-value="-5"]').press("Enter")
                expect(report.locator("dialog img")).to_be_visible()
                report.keyboard.press("Escape")
                report.emulate_media(media="print")
                expect(differences.last).to_be_visible()
                assert report.pdf(format="A4").startswith(b"%PDF-")
                report.emulate_media(media="screen")
    finally:
        report.close()
        find('#g-toolbar [data-eye="OU"]').click()
        oct_cell.locator(".rt-dot").last.click()


def check_single_reports(page, find):
    """The two selected VF files differ in aspect ratio and reviewed measurements."""
    from playwright.sync_api import expect

    report = page.context.browser.new_page(offline=True, service_workers="block")
    errors = []
    report.on("pageerror", lambda exc: errors.append(str(exc)))
    try:
        for chart in (False, True):
            find("#g-export").click()
            proof = find(".r-proof")
            timeline = proof.get_by_label("影像時間軸", exact=True)
            trend = proof.get_by_label("趨勢圖", exact=True)
            timeline.uncheck()
            trend.uncheck()
            download = proof.get_by_text("下載單檔網頁")
            expect(download).to_be_disabled()
            (trend if chart else timeline).check()
            with page.expect_download() as result:
                download.click()
            with TemporaryDirectory() as temp:
                path = Path(temp) / "single.html"
                result.value.save_as(path)
                report.goto(path.as_uri())
                expect(report.locator(".paper-tabs")).to_have_count(0)
                expect(report.locator("#timeline")).to_have_count(int(not chart))
                expect(report.locator("#chart")).to_have_count(int(chart))
                if chart:
                    report.locator('.gt-point[data-exam="Fovea"][data-value="30"]').press("Enter")
                    expect(report.locator("dialog .paper-position")).to_have_text("1 / 2")
                    report.keyboard.press("Escape")
                    report.locator(".gt-state").press("Enter")
                else:
                    expect(report.locator("#course")).to_have_count(0)
                    readings = report.locator(".paper-metrics:visible button")
                    expect(readings.last).to_have_text("OD Fovea 30 dB · 已核對")
                    report.locator('figure [data-step="1"]').click()
                    expect(readings.last).to_have_text("OD Fovea Off · 待核對")
                    readings.last.click()
                expect(report.locator("dialog .paper-position")).to_have_text("2 / 2")
                assert report.locator("dialog img").evaluate(
                    "async img=>{await img.decode();return img.naturalHeight>img.naturalWidth}")
                report.keyboard.press("Escape")
                assert not errors, errors
    finally:
        report.close()


def check_headers(find, narrow=False):
    """Header toggles and picks use separate hit targets, even when scrolling."""
    from playwright.sync_api import expect

    head = find(".rt-head-viewport")
    vf = head.locator(".rt-column").nth(1)
    toggle = vf.locator("button")
    day = find(".g-day").first
    report = day.locator('[data-column="vf"] .g-photo').first
    check = vf.locator("input")
    find("#g-all").click()
    expect(check).to_be_checked()
    if narrow:
        toggle.focus()
    vf.locator(".rt-column-pick").click(position={"x": 3, "y": 4})
    expect(check).not_to_be_checked()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    check.check()
    width = vf.bounding_box()["width"]
    assert toggle.bounding_box()["width"] == width
    vf.click(position={"x": width - 4, "y": 4})
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(toggle).to_be_focused()
    toggle.press("Space")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(toggle).to_be_focused()
    toggle.press("Enter")
    if not narrow:
        day.locator('[data-column="vf"] button').click()
        expect(report).to_be_focused()
        toggle.click()
    day.locator(".rt-shortcuts button.rt-closed").click()
    expect(report).to_be_focused()
    expect(check).to_be_checked()
    assert report.evaluate("b => b.getBoundingClientRect().top >= "
                           "document.querySelector('.rt-head-viewport').getBoundingClientRect().bottom - 1")
    day.locator(".rt-fold-date").click()
    expect(day.locator(".rt-shortcuts")).to_have_count(0)
    expect(day.locator(".rt-fold-date")).to_have_attribute("aria-expanded", "false")
    assert day.evaluate("d=>d.offsetHeight < 40 && !d.querySelector('.g-values,.g-cell,.g-meds')")
    find("#g-restore-dates").click()
    expect(day.locator(".rt-shortcuts button:not(.rt-soap)")).to_have_count(3)
    expect(find("#g-restore-dates")).to_be_hidden()
    find(".g-day").last.evaluate("el=>el.scrollIntoView({block:'center'})")
    assert abs(head.evaluate("el=>el.getBoundingClientRect().top")) < 1
    assert find("body").evaluate("b=>b.scrollWidth <= b.clientWidth+1")
    head.evaluate("()=>window.scrollTo(0,0)")


def check_events(find, screenshot):
    """A manual-only date, a medication edit, and deletion from both views."""
    from playwright.sync_api import expect

    find("#g-add").click()
    editor = find("#g-body .g-editor")
    expect(editor).to_contain_text("本機此帳號")
    editor.locator("[name=date]").fill("2023-03-07")
    editor.locator("[name=end]").fill("2023-03-14")
    editor.locator("[name=drug]").fill("Isobide")
    expect(editor.locator("[name=oral]")).to_be_checked()
    expect(editor.locator("[name=oral]")).to_be_disabled()
    expect(editor.locator(".g-known")).to_contain_text("Isosorbide Solution 70% 1ml")
    expect(editor.locator("[name=eye]")).to_be_disabled()
    editor.locator("[name=frequency]").fill("BID")
    screenshot("manual-medication")
    editor.locator("[type=submit]").click()
    expect(find("#g-saved")).to_contain_text("已儲存")
    expect(find(".g-day")).to_have_count(5)
    extra = find('.g-day[data-date="2023-03-07"]')
    expect(extra.locator(".g-entry input")).to_have_count(1)
    expect(extra.locator(".g-rx")).to_contain_text("手動")
    extra.locator(".g-rx").click()
    expect(editor.locator("[name=drug]")).to_have_value("Isobide")
    expect(editor.locator("[name=end]")).to_have_value("2023-03-14")
    editor.locator("[name=frequency]").fill("QD")
    editor.locator("[type=submit]").click()
    expect(extra.locator(".g-rx")).to_contain_text("QD")
    find("#g-trend-tab").click()
    find("#g-manual").click()
    find(".g-record").click()
    editor.locator("[data-delete]").click()
    editor.locator("[data-keep]").click()
    editor.locator("[data-delete]").click()
    editor.locator("[data-confirm]").click()
    expect(find("#g-manual")).to_be_hidden()
    find("#g-timeline-tab").click()
    expect(find(".g-day")).to_have_count(4)


def browser_test(preview):
    from playwright.sync_api import expect, sync_playwright

    origin, token, readonly, release = json.load(sys.stdin)
    assert urlsplit(origin).hostname == "127.0.0.1"
    errors = []
    with sync_playwright() as client:
        browser = client.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1480, "height": 920}, service_workers="block")
        page.set_default_timeout(10000)
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin+"/") else route.abort())
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("requestfailed", lambda req: errors.append((urlsplit(req.url).path, req.failure))
                if req.resource_type in ("script", "fetch") and req.failure != "net::ERR_ABORTED" else None)
        if readonly:
            page.on("request", lambda req: errors.append("unexpected write in read-only mode")
                    if req.url.endswith(("/glaucoma/queue", "/glaucoma/capture", "/glaucoma/extract", "/glaucoma/verify")) else None)
        page.on("response", lambda res: errors.append((res.status, urlsplit(res.url).path)) if res.status >= 400 else None)
        frame = page.frame_locator("#moduleFrame")
        find = frame.locator

        def screenshot(name):
            if preview:
                preview.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=preview / (name + ".png"))

        try:
            page.goto(origin + "/#" + token)
            expect(page.locator("#manualMembers input")).to_have_count(2)
            if readonly:
                page.locator('[data-tool="glaucoma"]').click()
                expect(page.locator("#toolStart")).to_be_enabled()
                page.locator("#toolStart").click()
                expect(find(".g-day")).to_have_count(4)
                for selector in ("#r-handoff", "#r-refresh", "#r-queue", "#g-add"):
                    expect(find(selector)).to_be_hidden()
                find(".rt-cst-reading").filter(has_text="-4.21").first.click()
                expect(find(".g-capture-panel input").first).not_to_be_editable()
                expect(find(".g-capture-panel button[type=submit]")).to_have_count(0)
                find("#g-close").click()
                find('.g-cell[data-column=vf] .g-photo').first.click()
                expect(find("#g-source .rt-dot")).to_have_count(2)
                expect(find("#g-source .rt-original img")).to_be_visible()
                find("#g-close").click()
                find(".rt-soap").first.click()
                expect(find("#g-body .soap-view")).to_contain_text("合成病歷 "+FIRST+" / 3")
                assert not errors, errors
                print("PASS: read-only local course, full visual field report and SOAP")
                return
            page.locator('[data-use-tool="glaucoma"]').click()
            expect(page.locator("#toolWorkspaceLabel")).to_have_text("青光眼分析")
            page.locator("#toolStart").click()
            expect(find("#r-queue span")).to_contain_text("2 / 2", timeout=30000)
            # Hold local inference until the operator has left the viewer.
            # The shell alone must report the remaining work and completion.
            utility = page.locator("#utilityButton")
            panel = page.locator("#utilityPanel")
            card = panel.locator("#captureProgress")
            expect(utility).to_be_visible()
            expect(panel).to_be_hidden()
            expect(card.locator(".capture-label")).to_have_text("青光眼 OCR", timeout=15000)
            page.locator('[data-page="patients"]').click()
            expect(page.locator("#modulePage")).to_be_hidden()
            expect(utility).to_be_in_viewport(ratio=0.98)
            # Drag the launcher and verify that its former footprint is usable.
            initial_box = utility.bounding_box()
            x, y = initial_box["x"] + 23, initial_box["y"] + 23
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(45, 46, steps=8)
            page.mouse.up()
            expect(panel).to_be_hidden()
            assert utility.bounding_box()["x"] < 35
            assert page.evaluate("([x,y])=>!document.elementFromPoint(x,y).closest('#utilityDock')", [x, y])
            utility.press("ArrowRight")
            assert utility.bounding_box()["x"] > 35
            utility.click()
            expect(panel).to_be_visible()
            expect(panel).to_be_in_viewport(ratio=0.98)
            expect(card).to_be_in_viewport(ratio=0.98)
            expect(card.locator(".capture-details")).to_contain_text("切換功能後仍會繼續")
            assert FIRST not in card.inner_text() and SECOND not in card.inner_text()
            page.keyboard.press("Escape")
            expect(panel).to_be_hidden()
            expect(utility).to_be_focused()
            utility.click()
            page.locator("#utilityPosition").select_option(label="右下角")
            expect(panel).to_be_hidden()
            assert utility.bounding_box()["x"] > 1300
            page.set_viewport_size({"width": 390, "height": 844})
            expect(utility).to_be_in_viewport(ratio=0.98)
            screenshot("utility-collapsed")
            utility.click()
            expect(panel).to_be_in_viewport(ratio=0.98)
            expect(card).to_be_in_viewport(ratio=0.98)
            assert card.evaluate("e => e.scrollWidth <= e.clientWidth + 1 && e.getBoundingClientRect().right <= innerWidth + 1")
            screenshot("background-capture")
            Path(release).touch()
            notices = panel.locator("#utilityNotices")
            expect(notices).to_contain_text("青光眼 OCR 已完成", timeout=20000)
            expect(notices).to_be_visible()
            expect(card).to_be_hidden()
            expect(page.locator("#modulePage")).to_be_hidden()
            panel.locator("#utilityClear").click()
            expect(notices).not_to_contain_text("青光眼 OCR 已完成")
            if panel.is_visible():
                page.keyboard.press("Escape")
            expect(panel).to_be_hidden()
            page.set_viewport_size({"width": 1480, "height": 920})
            page.locator('[data-tool="glaucoma"]').click()
            expect(find(".g-day")).to_have_count(4)
            expect(find(".g-rx").filter(has_text="慢箋").first).to_be_visible()
            expect(find('.g-cell[data-column=oct] .g-photo img').first).to_have_js_property("complete", True)
            expect(find(".rt-column-head .rt-caption")).to_have_text(["OCT", "VF", "Color"])
            expect(find("#g-latest, #r-header #g-history")).to_have_count(0)
            expect(find(".rt-commands #g-history")).to_be_visible()
            expect(find(".rt-filter #g-restore")).to_be_disabled()
            expect(find(".rt-rail .g-value").first).to_be_visible()
            expect(find(".g-strip .g-value")).to_have_count(0)
            expect(find(".g-day").first.locator(".g-values .rt-acuity")).to_have_count(2)
            expect(find(".g-cell[data-column=vf] .g-photo")).to_have_count(4)
            check_capture(find, screenshot)
            oct_image = find('.g-cell[data-column=oct] .g-photo img').first.element_handle()
            vf = find(".g-cell[data-column=vf]").first
            expect(vf.locator(".g-pager")).to_contain_text("1 / 2")
            check_vf(vf.locator(".g-photo img"), portrait=False)
            dots = vf.locator(".rt-dot")
            expect(dots).to_have_count(2)
            dots.last.click()
            expect(dots.last).to_have_attribute("aria-current","true")
            dots.last.press("ArrowRight")
            expect(dots.first).to_be_focused()
            dots.first.press("ArrowLeft")
            expect(dots.last).to_be_focused()
            dots.last.press("Home")
            expect(vf.locator(".rt-num")).to_have_text("1 / 2")
            vf.get_by_label("下一張").click()
            expect(vf.locator(".g-pager")).to_contain_text("2 / 2")
            check_vf(vf.locator(".g-photo img"))
            vf.locator(".g-photo").click()
            dialog = find("#g-source.rt-image-modal")
            image = dialog.locator(".rt-original img")
            pages = dialog.locator(".rt-num")
            expect(image).to_be_visible()
            expect(dialog.locator(".rt-dot")).to_have_count(2)
            expect(dialog.locator(".rt-dot").last).to_have_attribute("aria-current", "true")
            expect(dialog.locator(".rt-image-filter")).to_have_count(0)
            expect(dialog.locator("a[download]")).to_have_count(1)
            expect(dialog.get_by_text("新視窗開啟")).to_be_visible()
            first_src = image.get_attribute("src")
            for key, number in (("ArrowLeft", 1), ("ArrowRight", 2), ("ArrowRight", 1), ("End", 2), ("Home", 1)):
                page.keyboard.press(key)
                expect(pages).to_have_text(f"{number} / 2")
                assert (image.get_attribute("src") == first_src) == (number == 2)
            dialog.locator(".rt-dot").last.click()
            expect(pages).to_have_text("2 / 2")
            for mode in ("width", "height", "best"):
                fit = dialog.locator(f'button[data-fit="{mode}"]')
                fit.click()
                expect(fit).to_have_attribute("aria-pressed", "true")
            percent = dialog.locator(".rt-percent")
            percent.fill("125")
            percent.press("ArrowLeft")
            expect(pages).to_have_text("2 / 2")
            percent.press("Enter")
            expect(percent).to_have_value("125%")
            dialog.locator(".g-pick").uncheck()
            expect(vf.locator(".g-image-pick input")).not_to_be_checked()
            dialog.locator(".g-pick").check()
            screenshot("glaucoma-report-viewer")
            find(".attachment-compare input").click()
            expect(find(".attachment-compare input")).to_be_checked()
            launcher = dialog.locator("#utilityButton")
            expect(launcher).to_be_in_viewport(ratio=0.98)
            expect(dialog.locator("#utilityCompareCount")).to_have_text("1")
            viewer_rect = image.bounding_box()
            launcher.click()
            expect(dialog.locator("#utilityPanel")).to_be_in_viewport(ratio=0.98)
            expect(dialog.locator("#utilityPanel")).to_be_focused()
            page.keyboard.press("ArrowLeft")
            expect(pages).to_have_text("2 / 2")
            expect(dialog.locator("#utilityPanel")).to_be_visible()
            assert image.bounding_box() == viewer_rect
            screenshot("utility-report")
            page.keyboard.press("Escape")
            expect(dialog.locator("#utilityPanel")).to_be_hidden()
            expect(dialog).to_be_visible()
            launcher.click()
            expect(dialog.locator("#utilityPanel")).to_be_visible()
            image.click()
            expect(dialog.locator("#utilityPanel")).to_be_hidden()
            expect(dialog).to_be_visible()
            expect(pages).to_have_text("2 / 2")
            expect(find(".attachment-compare input")).to_be_checked()
            # A backdrop click closes only the topmost layer.
            launcher.click()
            expect(dialog.locator("#utilityPanel")).to_be_visible()
            click_backdrop(page, dialog, "#moduleFrame")
            expect(dialog.locator("#utilityPanel")).to_be_hidden()
            expect(dialog).to_be_visible()
            expect(pages).to_have_text("2 / 2")
            launcher.click()
            percent.click()
            expect(dialog.locator("#utilityPanel")).to_be_hidden()
            find(".attachment-compare input").focus()
            page.keyboard.press("ArrowLeft")
            expect(pages).to_have_text("1 / 2")
            expect(percent).to_have_value("125%")
            expect(find(".attachment-compare input")).not_to_be_checked()
            find(".attachment-compare input").click()
            expect(find(".attachment-compare input")).to_be_checked()
            launcher.click()
            expect(dialog.locator("#utilityPanel")).to_be_visible()
            click_backdrop(page, dialog, "#moduleFrame")
            expect(dialog.locator("#utilityPanel")).to_be_hidden()
            expect(dialog).to_be_visible()
            expect(pages).to_have_text("1 / 2")
            expect(percent).to_have_value("125%")
            expect(find(".attachment-compare input")).to_be_checked()
            click_backdrop(page, dialog, "#moduleFrame")
            expect(dialog).to_be_hidden()
            expect(vf.locator(".g-photo")).to_be_focused()
            expect(panel).to_be_hidden()
            utility.click()
            panel.locator("#fileCompareTray").click()
            images = page.locator(".file-compare-pane img")
            expect(images).to_have_count(2)
            for compared in images.all():
                expect(compared).to_have_js_property("complete", True)
                assert compared.evaluate("img => img.naturalWidth > 0")
                assert "glaucoma=1" in compared.get_attribute("src")
            page.keyboard.press("Escape")
            expect(vf.locator(".g-pager")).to_contain_text("2 / 2")
            assert oct_image.evaluate("img => img.isConnected && img.naturalWidth > 0")
            find('[data-column="oct"] .g-pager .rt-next').first.click()
            expect(find('[data-column="oct"] .g-pager').first).to_contain_text("2 / 2")
            find('.g-cell[data-column=oct] .g-photo img').first.evaluate("img => img.decode()")
            screenshot("timeline")
            check_report(page, find, preview)
            check_headers(find)
            check_events(find, screenshot)
            find("#g-filter").click()
            first_day = find(".g-day").first.get_attribute("data-date")
            find('#g-filters [name="start"]').fill(first_day)
            find('#g-filters [name="start"]').press("Tab")
            expect(find(".g-day")).to_have_count(1)
            find('#g-kinds [value="color"]').uncheck()
            expect(find('[data-column="color"]')).to_have_count(0)
            for kind in ("oct", "vf"):
                find(f'#g-kinds [value="{kind}"]').uncheck()
            # A measurement-only visit does not reserve space for blank images.
            expect(find(".g-day .rt-exam")).to_have_count(0)
            expect(find(".g-day .g-values")).to_be_visible()
            expect(find(".g-day .g-meds")).to_be_visible()
            for kind in ("oct", "vf", "color"):
                find(f'#g-kinds [value="{kind}"]').check()
            find("#g-reset").click()
            expect(find(".g-day")).to_have_count(4)
            find("#g-dates").click()
            expect(find(".rt-date-list input")).to_have_count(4)
            find(".rt-date-list input").first.uncheck()
            find("#g-body .rt-primary").click()
            expect(find(".rt-folded-day")).to_have_count(1)
            find("#g-restore-dates").click()
            expect(find(".rt-folded-day")).to_have_count(0)
            find('#g-toolbar [data-view="trend"]').click()
            expect(find('.gt-point[data-exam="IOP-pneumo"]')).to_have_count(8)
            expect(find('.gt-point[data-exam="Va"]')).to_have_count(8)
            screenshot("trend")
            vf_markers = find('.gt-report[data-kind="vf"]')
            expect(vf_markers).to_have_count(4)
            vf_markers.last.click()
            expect(dialog.locator(".rt-dot")).to_have_count(2)
            expect(image).to_be_visible()
            page.keyboard.press("ArrowRight")
            expect(pages).to_have_text("2 / 2")
            page.keyboard.press("Escape")
            azarga = find('.gt-rx[data-drug="Azarga"]')
            start, end = azarga.get_attribute("data-start"), azarga.get_attribute("data-end")
            azarga.click()
            expect(find("#g-title")).to_contain_text(f"{start} 至 {end}")
            expect(find("#g-body .soap-view")).to_contain_text("合成病歷 "+FIRST+" / 1")
            expect(find("#g-body .soap-view")).to_contain_text("慢性處方箋")
            find("#g-close").click()
            find('#g-toolbar [data-eye="OS"]').click()
            expect(find('.gt-point[data-eye="OD"]')).to_have_count(0)
            expect(find(".gt-point[data-difference]")).to_have_count(0)
            expect(find('.gt-rx[data-drug="Azarga"]')).to_have_count(0)
            expect(vf_markers).to_have_count(4)
            find('#g-toolbar [data-eye="OD"]').click()
            expect(find('.gt-point[data-eye="OS"]')).to_have_count(0)
            expect(find('.gt-rx[data-drug="Azarga"]')).to_have_count(1)
            expect(vf_markers).to_have_count(4)
            expect(find('.gt-report[data-kind="color"]')).to_have_count(4)
            find(".gt-nav select").select_option(index=1)
            selected_date = find(".gt-nav select").input_value()
            find('.gt-toolbar button').filter(has_text="logMAR").click()
            find("#r-rows input").first.check()
            find("#r-search").fill(SECOND)
            find("#r-rows button:visible").click()
            expect(find("#r-patient")).to_contain_text(SECOND)
            expect(find(".g-rx").filter(has_text="高滲透壓藥物")).to_have_count(2)
            find("#g-trend-tab").click()
            find('.gt-class-filter[data-mechanism=hyperosmotic]').click()
            for eye in ("OD", "OS", "OU"):
                find(f'#g-toolbar [data-eye="{eye}"]').click()
                expect(find(".gt-rx")).to_have_count(2)
            screenshot("hyperosmotic")
            find('.gt-rx[data-drug=Mannitol]').click()
            expect(find("#g-body .soap-view")).to_contain_text("合成病歷 "+SECOND+" / 3")
            find("#g-close").click()
            find("#r-search").fill("")
            find("#r-rows button").first.click()
            expect(find("#g-trend")).to_be_visible()
            expect(find(".gt-nav select")).to_have_value(selected_date)
            expect(find('.gt-toolbar button').filter(has_text="logMAR")).to_have_attribute("aria-pressed", "true")
            expect(find("#r-rows input").first).to_be_checked()
            find("#r-toggle").click()
            expect(find("#r-patients")).to_be_hidden()
            find("#r-toggle").click()
            find("#r-refresh").click()
            find('[data-months="0"]').click()
            expect(find("#r-range-warning")).to_be_visible()
            find("#r-range-cancel").click()
            page.set_viewport_size({"width": 460, "height": 860})
            expect(find("#r-patients")).to_be_hidden()
            find('[data-view="timeline"]').click()
            expect(find(".g-day")).to_have_count(4)
            expect(find(".g-cell[data-column=vf] .g-photo")).to_have_count(4)
            expect(vf.locator(".g-pager")).to_contain_text("2 / 2")
            check_vf(vf.locator(".g-photo img"))
            screenshot("narrow")
            vf.locator(".rt-cst-reading").first.click()
            capture = find("#g-source.clinical-capture")
            expect(capture).to_be_visible()
            assert capture.evaluate("""d=>d.scrollWidth<=d.clientWidth+1 &&
                d.querySelector('.rt-original').getBoundingClientRect().bottom <=
                d.querySelector('.clinical-capture-fields').getBoundingClientRect().top""")
            screenshot("glaucoma-capture-narrow")
            find("#g-close").click()
            find(".g-cell[data-column=oct] .rt-cst-reading").first.click()
            expect(capture.locator("output[data-rnfl]")).to_have_count(3)
            assert capture.locator(".g-capture-panel").evaluate("p=>p.scrollWidth<=p.clientWidth+1")
            screenshot("glaucoma-rnfl-narrow")
            find("#g-close").click()
            check_headers(find, narrow=True)
            assert find("body").evaluate("b=>b.scrollWidth <= b.clientWidth+1")
            vf.locator(".g-expand-report").click()
            expect(vf.locator(".g-photo")).to_have_count(2)
            assert find("body").evaluate("b=>b.scrollWidth <= b.clientWidth+1")
            vf.locator(".g-photo").first.click()
            expect(pages).to_have_text("1 / 2")
            page.keyboard.press("ArrowRight")
            expect(pages).to_have_text("2 / 2")
            expect(percent).to_be_enabled()
            assert dialog.evaluate("d => d.scrollWidth <= d.clientWidth+1 && d.offsetWidth <= innerWidth")
            screenshot("glaucoma-report-viewer-narrow")
            page.keyboard.press("Escape")
            expect(vf.locator(".g-photo").first).to_be_focused()
            vf.locator(".g-expand-report").click()
            expect(vf.locator(".rt-num")).to_have_text("2 / 2")
            find("#r-toggle").click()
            expect(find("#r-patients")).to_be_visible()
            page.set_viewport_size({"width": 1480, "height": 920})
            find("#r-handoff").click()
            page.locator("#handoffModule").select_option("surgery")
            with page.expect_response("**/tools/handoff") as saved:
                page.locator("#handoffOpen").click()
            assert saved.value.ok and saved.value.request.post_data_json["mrns"] == [FIRST]
            expect(page.locator("#toolWorkspaceLabel")).to_have_text("刀表更新")
            page.locator('[data-tool="glaucoma"]').click()
            expect(find("#r-patient")).to_contain_text(FIRST)
            expect(find("#r-rows input").first).to_be_checked()
            expect(find('[data-column="oct"] .g-pager').first).to_contain_text("2 / 2")
            expect(vf.locator(".g-pager")).to_contain_text("2 / 2")
            expect(find('#g-toolbar [data-eye="OD"]')).to_have_attribute("aria-pressed", "true")
            assert not errors, errors
        except Exception:
            screenshot("failed")
            print(errors, file=sys.stderr)
            print(find("body").inner_text()[:800], file=sys.stderr)
            raise
        finally:
            browser.close()
    print("PASS: glaucoma course, single VF column, SOAP, trend links, main shell, narrow layout and handoff")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser-python", default=sys.executable)
    parser.add_argument("--preview-dir", type=Path)
    parser.add_argument("--browser", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.browser:
        return browser_test(args.preview_dir)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from vghks_bot.bot import BotApplication
    from vghks_bot.bot_server import BotServer
    from vghks_bot.settings import Settings

    def run(tmp, readonly):
        app = BotApplication(Settings(), Path(tmp), fixture(), read_only=readonly)
        try:
            if not readonly:
                key = app.login({"username": "TEST", "password": "synthetic", "remember": True})["account"]["id"]
                work = app.workspace(key)
                work.analysis.glaucoma_queue.delay = lambda *_: 0
                profiles = [{"mrn": mrn, "name": f"合成病人{i}"} for i, mrn in enumerate((FIRST, SECOND), 1)]
                for member in profiles:
                    work.review.db.save("profile", {**member, "id": member["mrn"], "status": "resolved"})
                work.review.db.save("draft", {"id": "current", "manual": profiles})
            with BotServer(0, app) as server:
                thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
                thread.start()
                try:
                    cmd = [args.browser_python, "-B", __file__, "--browser"]
                    if args.preview_dir:
                        cmd.extend(["--preview-dir", str(args.preview_dir)])
                    subprocess.run(cmd, check=True, input=json.dumps([server.origin, app.launch_token, readonly, str(release)]),
                                   text=True, timeout=90)
                finally:
                    server.shutdown()
                    thread.join(5)
        finally:
            app.close()

    with TemporaryDirectory() as tmp:
        from async_helpers import wait_until

        release = Path(tmp) / "left-viewer"

        def held_capture(*args, **kwargs):
            wait_until(release.exists, label="operator left the viewer", timeout=45)
            return synthetic_capture(*args, **kwargs)

        with patch("vghks_bot.image_analysis.ImageAnalysis.glaucoma", side_effect=held_capture):
            run(tmp, False)
            run(tmp, True)


if __name__ == "__main__":
    main()
