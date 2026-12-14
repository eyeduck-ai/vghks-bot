"""Offline component smoke test. Run python -B tests/glaucoma_trend_ui.py with Playwright and Edge."""
import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "vghks_bot" / "static"


def verify(page, preview=None):
    page.set_content('<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><main></main></html>')
    for name in ("clinical-ui.css", "retina-shell.css", "glaucoma-trend.css"):
        page.add_style_tag(path=STATIC / name)
    page.add_script_tag(path=STATIC / "glaucoma-trend.js")
    page.evaluate("""() => {
      const visit = (date, od, os, va, exams) => ({
        date, measurements:[
          {exam:"IOP-pneumo", side:"OD", raw:String(od), value:od, unit:"mmHg"},
          {exam:"IOP-pneumo", side:"OS", raw:String(os), value:os},
          {exam:"Va", side:"OD", raw:va}, {exam:"Va", side:"OS", raw:"0.8"}
        ], reports:exams.map(kind=>({kind,id:kind+date,
          images:kind==="vf" ? ["a","b"].map(digest=>({digest,mime:"image/jpeg"})) : []}))
      });
      window.data = {start:"2026-01-01", end:"2026-05-01", dates:[
        visit("2026-04-01", 17, 13, "0.9", ["oct","vf","color"]),
        visit("2026-01-01", 24, 18, "20/40", ["vf"]),
        visit("2026-01-31", 20, 16, "CF", ["oct"])
      ], medications:[
        {drug:"Latanoprost",name:"Latanoprost Oph Sol",eye:"OU",start:"2025-12-01",end:"2026-02-28",
          frequency:"QD",chronic:true,visit_id:"prior",mechanisms:["prostaglandin"]},
        {drug:"Cosopt",name:"Cosopt Oph Sol",eye:"OS",start:"2026-01-31",end:"",visit_id:"unknown",
          mechanisms:["beta","cai"],ingredients:["Timolol","Dorzolamide"]},
        {drug:"Latanoprost",name:"Latanoprost Oph Sol",eye:"OU",start:"2026-02-20",end:"2026-05-20",
          frequency:"QD",chronic:true,visit_id:"later",mechanisms:["prostaglandin"]}
      ]};
      data.dates[2].measurements.push(
        {exam:"IOP-recheck",side:"OD",raw:"15",value:15},
        {exam:"IOP-pneumo",side:"OS",raw:"14",value:14},
        {exam:"VAcC",side:"OS",raw:"0.7"},
        {exam:"Va",side:"",raw:"<img onerror=invalid>"});
      window.chart = GlaucomaTrend.mount(document.querySelector("main"), data, {
        report:report=>window.opened=[report.id,report.images.length],
        soap:id=>window.opened=id, day:iso=>window.opened=iso});
    }""")
    picker = page.get_by_label("趨勢圖日期")
    expect(picker).to_have_value("2026-04-01")
    if preview:
        page.screenshot(path=preview / "glaucoma-trend.png", full_page=True)
    expect(page.locator('.gt-series[data-exam="IOP-pneumo"][data-eye="OD"]')).to_have_count(2)
    expect(page.locator('.gt-series[data-exam="IOP-pneumo"][data-eye="OS"]')).to_have_count(0)
    expect(page.locator('.gt-series[data-exam="Va"][data-eye="OD"]')).to_have_count(0)
    expect(page.locator('.gt-point[data-exam="Va"][data-value="0.5"]')).to_have_count(1)
    expect(page.locator(".gt-point.gt-secondary")).to_have_count(2)
    combo = page.locator('.gt-rx[data-drug="Cosopt"]')
    expect(combo).to_have_count(1)
    expect(combo.locator(".gt-band")).to_have_count(2)
    assert len(set(combo.locator(".gt-band").evaluate_all("nodes=>nodes.map(n=>getComputedStyle(n).fill)"))) == 2
    expect(page.locator(".gt-rx-count")).to_have_text("3 筆處方")
    for key in ("cai", "beta"):
        page.locator(f'.gt-class-filter[data-mechanism="{key}"]').click()
        expect(page.locator(".gt-rx")).to_have_count(1)
        expect(combo).to_have_attribute("data-mechanisms", "beta cai")
        expect(page.locator(".gt-rx-count")).to_have_text("1 筆處方")
    page.locator('.gt-class-filter[data-mechanism=""]').click()
    expect(page.locator('.gt-class-filter[data-mechanism="alpha"]')).to_be_disabled()
    dates = page.locator('.gt-point[data-exam="IOP-pneumo"][data-eye="OD"]').evaluate_all(
        "nodes=>nodes.map(node=>node.transform.baseVal.getItem(0).matrix.e)")
    assert abs((dates[1] - dates[0]) / (dates[2] - dates[0]) - 1/3) < .001
    prior = page.locator('.gt-rx[data-start="2025-12-01"]')
    left, row = prior.evaluate("node=>[node.transform.baseVal.getItem(0).matrix.e,node.transform.baseVal.getItem(0).matrix.f]")
    assert left == dates[0]
    assert row != page.locator('.gt-rx[data-start="2026-02-20"]').evaluate(
        "node=>node.transform.baseVal.getItem(0).matrix.f")
    prior.hover()
    expect(page.locator(".gt-tip")).to_contain_text("2025-12-01 至 2026-02-28")
    expect(page.locator('.gt-report[data-kind="vf"]')).to_have_count(2)
    expect(page.locator(".gt-report[data-eye]")).to_have_count(0)
    page.locator('.gt-report[data-date="2026-04-01"][data-kind="vf"]').click()
    assert page.evaluate("opened") == ["vf2026-04-01", 2]
    page.locator('.gt-report[data-kind="color"]').press("Enter")
    assert page.evaluate("opened") == ["color2026-04-01", 0]
    page.locator('.gt-rx[data-end=""]').click()
    assert page.evaluate("opened") == "unknown"
    expect(picker).to_have_value("2026-01-31")
    detail = page.locator(".gt-detail")
    expect(detail).to_contain_text("天數未明")
    expect(detail).to_contain_text("β-blocker")
    expect(detail).to_contain_text("CAI")
    expect(detail).to_contain_text("CF")
    expect(detail).to_contain_text("<img onerror=invalid>")
    expect(detail.locator("img")).to_have_count(0)
    expect(detail).to_contain_text("2025-12-01 至 2026-02-28")
    page.get_by_label("查看當日時間軸").click()
    assert page.evaluate("opened") == "2026-01-31"
    page.get_by_label("logMAR 視力，正值向下").click()
    expect(detail).to_contain_text("logMAR")
    expect(picker).to_have_value("2026-01-31")
    page.get_by_label("放大時間軸").click()
    assert page.locator(".gt-scroll").evaluate("node=>node.scrollWidth>node.clientWidth")
    page.set_viewport_size({"width": 355, "height": 830})
    page.get_by_label("顯示完整期間").click()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    if preview:
        page.screenshot(path=preview / "glaucoma-trend-narrow.png", full_page=True)
    page.evaluate("""chart.update({...data, dates:data.dates.map(day=>({...day,
        measurements:day.measurements.filter(m=>m.side==="OD")}))})""")
    expect(page.locator('.gt-point[data-eye="OS"]')).to_have_count(0)
    expect(page.locator('.gt-report[data-kind="vf"]')).to_have_count(2)
    prior.click()
    assert page.evaluate("opened") == "prior"
    page.evaluate("""() => {
        document.querySelector("main").hidden = true;
        chart.update({...data, dates:[data.dates[2]], medications:[], start:"", end:""});
        document.querySelector("main").hidden = false;
    }""")
    expect(page.locator(".gt-rx")).to_have_count(0)
    expect(page.locator('.gt-report[data-kind="oct"]')).to_be_visible()
    expect(page.get_by_label("放大時間軸")).to_be_disabled()
    page.evaluate("chart.update({...data, dates:[]})")
    expect(page.locator(".gt-rx")).to_have_count(3)
    page.evaluate("chart.update({...data, dates:[], medications:[]})")
    expect(page.locator(".gt-empty")).to_be_visible()
    page.evaluate("chart.destroy()")
    expect(page.locator(".gt-view")).to_have_count(0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--preview-dir", type=Path)
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        try:
            page = browser.new_page(offline=True, service_workers="block")
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.set_default_timeout(4000)
            verify(page, args.preview_dir)
            assert not errors, errors
        finally:
            browser.close()
    print("PASS: glaucoma trend, chart selection, prescriptions, reports and narrow layout")
