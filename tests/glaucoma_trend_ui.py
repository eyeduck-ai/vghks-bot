"""Offline component smoke test. Run python -B tests/glaucoma_trend_ui.py with Playwright and Edge."""
import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "vghks_bot" / "static"


def verify(page, preview=None):
    page.set_content('<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><main></main></html>')
    for name in ("palette.css", "clinical-ui.css", "retina-shell.css", "clinical-time-window.css", "glaucoma-trend.css"):
        page.add_style_tag(path=STATIC / name)
    page.add_script_tag(path=STATIC / "clinical-time-window.js")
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
        soap:id=>window.opened=id, day:iso=>window.opened=iso, event:item=>window.opened=item.id});
    }""")
    picker = page.get_by_label("趨勢圖日期")
    expect(picker).to_have_value("2026-04-01")
    expect(page.locator(".ctw-toolbar .ctw-measures label")).to_have_text(["IOP", "VA"])
    expect(page.locator(".ctw-toolbar .ctw-units button")).to_have_text(["Snellen", "logMAR"])
    # The upper limit follows the prescription coverage, not the last visit.
    expect(page.locator(".ctw-caption")).to_contain_text("2026-05-01")
    expect(page.locator(".ctw-legend")).to_contain_text("OD 右眼")
    expect(page.locator(".ctw-legend")).to_contain_text("空心標記為 IOP 複測、VAcC")
    assert page.locator(".ctw-legend").bounding_box()["y"] < page.locator(".gt-stage").bounding_box()["y"]
    expect(page.locator(".gt-note")).to_have_count(0)
    expect(page.locator(".ctw-aside .ctw-jump")).to_be_visible()
    assert page.locator(".ctw-aside").bounding_box()["x"] > page.locator(".ctw-chart").bounding_box()["x"]
    expect(page.locator(".ctw-detail .gt-link")).to_have_text(["OCT", "VF · 2 張", "Color"])
    page.locator(".ctw-detail .gt-link").nth(1).click()
    assert page.evaluate("opened") == ["vf2026-04-01", 2]
    page.get_by_label("上一個日期").click()
    expect(picker).to_have_value("2026-02-20")
    expect(page.locator(".ctw-aside .ctw-jump")).to_be_hidden()
    page.get_by_label("下一個日期").click()
    expect(picker).to_have_value("2026-04-01")
    if preview:
        page.screenshot(path=preview / "glaucoma-trend.png", full_page=True)
    expect(page.locator('.gt-series[data-exam="IOP-pneumo"][data-eye="OD"]')).to_have_count(2)
    expect(page.locator('.gt-series[data-exam="IOP-pneumo"][data-eye="OS"]')).to_have_count(0)
    expect(page.locator('.gt-series[data-exam="Va"][data-eye="OD"]')).to_have_count(0)
    expect(page.locator('.gt-point[data-exam="Va"][data-value="0.5"]')).to_have_count(1)
    expect(page.locator(".gt-point.gt-secondary")).to_have_count(2)
    va = page.get_by_role("checkbox", name="VA", exact=True)
    pressure = page.get_by_role("checkbox", name="IOP", exact=True)
    va.uncheck()
    expect(page.locator('.gt-point[data-exam^="V"],.gt-raw')).to_have_count(0)
    expect(page.locator(".ctw-units")).to_be_hidden()
    expect(page.locator(".gt-point")).not_to_have_count(0)
    pressure.uncheck()
    expect(page.locator(".gt-point,.gt-reading")).to_have_count(0)
    expect(page.locator(".gt-report")).to_have_count(5)
    va.check()
    expect(page.locator('.gt-point[data-exam^="IOP"]')).to_have_count(0)
    expect(page.locator(".gt-raw")).to_have_count(1)
    pressure.check()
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
    later = page.locator('.gt-rx[data-start="2026-02-20"]')
    assert row == later.evaluate("node=>node.transform.baseVal.getItem(0).matrix.f")
    expect(page.locator(".gt-run .gt-band")).to_have_count(1)
    prior.hover()
    expect(page.locator(".gt-tip")).to_contain_text("2025-12-01 至 2026-02-28")
    later.hover()
    expect(page.locator(".gt-tip")).to_contain_text("2026-02-20 至 2026-05-20")
    later.click()
    assert page.evaluate("opened") == "later"
    expect(page.locator(".gt-prescription")).to_have_count(2)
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
    page.get_by_role("button", name="logMAR", exact=True).click()
    expect(detail).to_contain_text("logMAR")
    expect(picker).to_have_value("2026-01-31")
    verify_events(page, preview)
    verify_hyperosmotic(page, preview)
    picker.select_option("2026-01-31")
    page.get_by_label("放大時間軸").click()
    assert page.locator(".gt-scroll").evaluate("node=>node.scrollWidth>node.clientWidth")
    page.set_viewport_size({"width": 355, "height": 830})
    page.get_by_label("顯示完整期間").click()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    controls = page.get_by_role("group", name="趨勢圖顯示區間").locator("button")
    expect(controls).to_have_text(["−", "6 個月", "12 個月", "18 個月", "全期", "＋"])
    assert controls.evaluate_all("buttons=>buttons.every(b=>b.offsetTop===buttons[0].offsetTop)")
    assert page.locator(".ctw-aside").bounding_box()["y"] > page.locator(".ctw-chart").bounding_box()["y"]
    if preview:
        page.screenshot(path=preview / "glaucoma-trend-narrow.png", full_page=True)
    page.evaluate("""chart.update({...data, dates:data.dates.map(day=>({...day,
        measurements:day.measurements.filter(m=>m.side==="OD")}))})""")
    expect(page.locator('.gt-point[data-eye="OS"]')).to_have_count(0)
    expect(page.locator('.gt-report[data-kind="vf"]')).to_have_count(2)
    expect(page.locator(".gt-run")).to_have_count(1)
    later.hover()
    expect(page.locator(".gt-tip")).to_contain_text("2026-02-20 至 2026-05-20")
    later.click()
    assert page.evaluate("opened") == "later"
    prior.click()
    assert page.evaluate("opened") == "prior"
    # On a single-day crop, both overlapping prescriptions remain clickable.
    page.evaluate('chart.update({...data, dates:[], start:"2026-02-21", end:"2026-02-21"})')
    expect(page.locator(".gt-run")).to_have_count(1)
    later.click()
    assert page.evaluate("opened") == "later"
    prior.click()
    assert page.evaluate("opened") == "prior"
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.evaluate("""() => {
        document.querySelector("main").hidden = true;
        chart.update({...data, dates:[data.dates[2]], medications:[], start:"", end:""});
        document.querySelector("main").hidden = false;
    }""")
    expect(page.locator(".gt-rx")).to_have_count(0)
    expect(page.locator('.gt-report[data-kind="oct"]')).to_be_visible()
    expect(page.get_by_label("放大時間軸")).to_be_disabled()
    for months in (6, 12, 18):
        expect(page.get_by_label(f"顯示最近 {months} 個月")).to_be_disabled()
    page.evaluate("chart.update({...data, dates:[]})")
    expect(page.locator(".gt-rx")).to_have_count(3)
    page.evaluate("chart.update({...data, dates:[], medications:[]})")
    expect(page.locator(".gt-empty")).to_be_visible()
    page.evaluate("chart.destroy()")
    verify_refills(page)
    expect(page.locator(".gt-view")).to_have_count(0)


def verify_events(page, preview):
    page.evaluate("""() => {
      const day = data.dates[2];
      const events = [
        {id:"ir",date:day.date,kind:"iridotomy",label:"Iridotomy",eye:"OS",source:"order"},
        {id:"tr",date:day.date,kind:"trabeculectomy",label:"Trabeculectomy",eye:"OD",source:"surgery"},
        {id:"other",date:day.date,kind:"other",label:"術式 <b>",eye:"",source:"manual",manual:true}
      ];
      const manual = {date:day.date,start:day.date,end:"2026-04-01",eye:"OS",mechanisms:["other"],
        drug:"Cosopt",id:"manual-rx",source:"manual",manual:true};
      const pachometry = {id:"pachy",kind:"pachometry",images:[{}]};
      chart.update({...data, dates:[...data.dates.slice(0,2),{...day,events,reports:[...day.reports,pachometry]}],
        medications:[...data.medications,manual]});
    }""")
    page.locator('.gt-report[data-kind="pachometry"]').click()
    assert page.evaluate("opened") == ["pachy", 1]
    expect(page.locator(".gt-detail")).to_contain_text("Pachometry")
    expect(page.locator(".gt-detail")).to_contain_text("手術紀錄 · Trabeculectomy · OD")
    expect(page.locator(".gt-detail")).to_contain_text("手動 · 術式 <b>")
    for kind, key in (("iridotomy", "ir"), ("trabeculectomy", "tr"), ("other", "other")):
        page.locator(f'.gt-event[data-kind="{kind}"]').press("Enter")
        assert page.evaluate("opened") == key
    page.locator(".gt-detail button", has_text="Iridotomy").click()
    assert page.evaluate("opened") == "ir"
    # A handwritten prescription can have the same name and date as a different
    # formulary drug. Its mechanism and click target must remain independent.
    page.locator('.gt-class-filter[data-mechanism="other"]').click()
    expect(page.locator(".gt-event")).to_have_count(3)
    expect(page.locator(".gt-rx")).to_have_count(1)
    manual = page.locator('.gt-rx[data-manual="true"]')
    manual.hover()
    expect(page.locator(".gt-tip")).to_contain_text("手動")
    expect(page.locator(".gt-tip")).not_to_contain_text("SOAP")
    manual.click()
    assert page.evaluate("opened") == "manual-rx"
    page.locator(".gt-detail button", has_text="Iridotomy").click()
    page.locator("button.gt-prescription").click()
    assert page.evaluate("opened") == "manual-rx"
    page.locator('.gt-class-filter[data-mechanism=""]').click()
    if preview:
        page.screenshot(path=preview / "glaucoma-events.png", full_page=True)
    page.evaluate("""chart.update({dates:[{date:"2026-03-30",reports:[],measurements:[],events:[
        {id:"only",kind:"other",label:"手動手術",manual:true}]}],medications:[]})""")
    page.locator(".gt-event").click()
    assert page.evaluate("opened") == "only"
    expect(page.locator(".gt-empty")).to_be_hidden()
    page.evaluate("""chart.update({dates:[],medications:["2026-03-30","2026-04-01"].map(start=>({
        start,end:"2026-04-03",manual:true,drug:"未指定用藥途徑".repeat(8),eye:"",mechanisms:["other"]
    }))})""")
    expect(page.locator(".gt-run")).to_have_count(0)
    expect(page.locator(".gt-prescription").first).to_contain_text("眼別未明")
    expect(page.locator(".gt-prescription").first).not_to_contain_text("OU")
    expect(page.locator(".gt-drug-label .gt-lane")).to_have_css("text-overflow", "ellipsis")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.evaluate("chart.update(data)")


def verify_hyperosmotic(page, preview):
    category = page.locator('.gt-class-filter[data-mechanism="hyperosmotic"]')
    expect(category).to_be_disabled()
    page.evaluate("""() => {
        const rx = (drug,start,end,visit_id,oral=false) => ({
            drug,start,end,visit_id,oral,eye:"",date:start,mechanisms:["hyperosmotic"]
        });
        chart.update({...data, medications:[...data.medications,
          rx("Isobide","2026-01-01","2026-01-31","oral",true),
          rx("Mannitol","2026-01-01","2026-01-01","first"),
          rx("Mannitol","2026-01-03","2026-01-03","second"),
          {...rx("客製藥物","2026-01-03","2026-02-03",""),manual:true,id:"custom"}
        ]});
    }""")
    expect(page.locator(".gt-class-filter")).to_have_text([
        "全部", "Prostaglandin", "β-blocker", "α-agonist", "CAI", "高滲透壓藥物", "其他"
    ])
    category.click()
    expect(page.locator(".gt-rx-count")).to_have_text("4 筆處方")
    expect(page.locator(".gt-rx")).to_have_count(4)
    expect(page.locator(".gt-run")).to_have_count(0)
    expect(page.locator(".gt-report")).to_have_count(5)
    expect(page.locator('.gt-rx[data-drug="Isobide"]')).to_contain_text("口服")
    expect(page.locator('.gt-rx[data-manual="true"] text')).to_have_count(0)
    expect(page.locator('.gt-band[data-mechanism="hyperosmotic"]')).to_have_count(4)
    bars = page.locator('.gt-rx[data-drug="Mannitol"]')
    expect(bars).to_have_count(2)
    for i, source in enumerate(["first", "second"]):
        bars.nth(i).hover()
        expect(page.locator(".gt-tip")).to_contain_text("高滲透壓藥物")
        expect(page.locator(".gt-tip")).not_to_contain_text("口服")
        expect(page.locator(".gt-tip")).not_to_contain_text("眼別")
        bars.nth(i).click()
        assert page.evaluate("opened") == source
        expect(page.locator(".gt-prescription strong", has_text="Mannitol")).to_have_text("Mannitol")
    expect(page.locator(".gt-prescription strong", has_text="Isobide")).to_have_text("Isobide · 口服")
    expect(page.locator(".gt-prescription strong", has_text="客製藥物")).to_have_text("手動 · 客製藥物")
    if preview:
        page.screenshot(path=preview / "glaucoma-hyperosmotic.png", full_page=True)
    category.click()
    page.evaluate("chart.update(data)")


def verify_refills(page):
    page.set_viewport_size({"width": 1440, "height": 860})
    page.evaluate("""() => {
      const rx = (start,end,fields={}) => ({drug:"Cosopt", eye:"OU", start, end, date:start,
        mechanisms:["beta","cai"], ...fields});
      const prescriptions = [
        rx("2026-01-01","2026-03-26",{chronic:true, months:3, estimated:true, double:true}),
        rx("2026-04-02","2026-04-08",{supplement:true}),
        rx("2026-04-02","2026-06-25",{chronic:true, months:3, extra:{start:"2026-04-02",end:"2026-04-08"}}),
        rx("2026-07-03","2026-08-28",{chronic:true, months:2}),
        rx("2026-07-04","2026-07-15",{eye:"OS"}),
        rx("2026-07-07","")
      ];
      const dates = [{date:"2026-03-30",reports:[],measurements:[]}];
      window.chart = GlaucomaTrend.mount(document.querySelector("main"),{dates, medications:prescriptions},
        {dateLabel:iso=>"第"+Math.round((Date.parse(iso)-Date.parse("2026-01-01"))/86400000+1)+"天"});
    }""")
    # Seven-day gaps join, eight-day gaps, other eyes and unknown ends do not.
    expect(page.locator(".gt-run")).to_have_count(1)
    expect(page.locator(".gt-run .gt-band")).to_have_count(2)
    expect(page.locator(".gt-rx .gt-part")).to_have_count(2)
    expect(page.locator(".gt-rx")).to_have_count(5)
    expect(page.locator(".gt-rx-count")).to_have_text("6 筆處方")
    for start, label in (("2026-01-01", "3MX2"), ("2026-04-02", "3M+1"), ("2026-07-03", "2M")):
        segment = page.locator(f'.gt-rx[data-start="{start}"]')
        expect(segment).to_contain_text(label)
        segment.hover()
        expect(page.locator(".gt-tip")).to_contain_text(label)
        expect(page.locator(".gt-tip")).not_to_contain_text("2026-")
        expect(page.locator(".gt-tip")).not_to_contain_text("SOAP")
        segment.click()
        expect(page.locator(".gt-prescription")).to_contain_text(label)
        expect(page.locator(".gt-prescription")).not_to_contain_text("2026-")
        expect(page.locator("button.gt-prescription")).to_have_count(0)
        if label == "3M+1":
            expect(page.locator(".gt-prescription")).to_contain_text("加開 第92天 至 第98天")
    page.get_by_label("趨勢圖日期").select_option("2026-03-30")
    expect(page.locator(".gt-prescription,.gt-covered")).to_have_count(0)
    page.evaluate("chart.destroy()")


def verify_long_course(page, preview=None):
    page.set_viewport_size({"width": 1290, "height": 940})
    page.evaluate("""() => {
      const dates = ["2019-01-02","2022-09-10","2024-02-29","2024-04-30","2024-11-12","2025-08-31"];
      window.course = {dates:dates.map((date,i)=>({date, reports:[{kind:"oct"}],
        measurements:[{exam:"Va", side:"OD", raw:String(.3 + i/10)}]})), medications:[]};
      window.state = {};
      window.openChart = () => GlaucomaTrend.mount(document.querySelector("main"),course,
        {report:()=>{},day:()=>{}},state);
      window.chart = openChart();
    }""")
    dates = page.locator(".ctw-range")
    scroller = page.locator(".gt-scroll")
    expect(dates).to_have_text("2024-02-29 – 2025-08-31")
    expect(page.get_by_label("顯示最近 18 個月")).to_have_attribute("aria-pressed", "true")
    assert scroller.evaluate("n=>Math.abs(n.scrollLeft+n.clientWidth-n.scrollWidth)<2")
    if preview:
        page.screenshot(path=preview / "glaucoma-time-window.png", full_page=True)
    pressed = page.locator('.ctw-controls [aria-pressed="true"]')
    page.get_by_label("顯示最近 6 個月").click()
    expect(pressed).to_have_text("6 個月")
    expect(dates).to_have_text("2025-02-28 – 2025-08-31")
    # Follow new data by calendar month, keeping the requested period across a remount.
    page.evaluate("""chart.update({...course, dates:[...course.dates,
        {...course.dates.at(-1),date:"2026-03-31"}]})""")
    expect(dates).to_have_text("2025-09-30 – 2026-03-31")
    page.evaluate("chart.destroy(); window.chart = openChart()")
    expect(dates).to_have_text("2025-02-28 – 2025-08-31")
    page.get_by_label("顯示最近 12 個月").click()
    expect(pressed).to_have_text("12 個月")
    expect(dates).to_have_text("2024-08-31 – 2025-08-31")
    page.evaluate("chart.update({...course,dates:course.dates.slice(-2)})")
    expect(dates).to_have_text("2024-11-12 – 2025-08-31")
    expect(pressed).to_have_text("全期")
    page.evaluate("chart.update(course)")
    expect(pressed).to_have_text("12 個月")
    scroller.press("0")
    expect(dates).to_have_text("2019-01-02 – 2025-08-31")
    assert scroller.evaluate("n=>n.scrollWidth===n.clientWidth")
    scroller.press("=")
    expect(dates).not_to_have_text("2019-01-02 – 2025-08-31")
    scroller.press("-")
    expect(dates).to_have_text("2019-01-02 – 2025-08-31")
    page.get_by_label("顯示最近 18 個月").click()
    start = page.get_by_label("調整顯示起日")
    end = page.get_by_label("調整顯示迄日")
    pan = page.get_by_label("平移顯示區間")
    start.press("ArrowRight")
    expect(dates).to_have_text("2024-03-01 – 2025-08-31")
    end.press("Shift+ArrowLeft")
    expect(dates).to_have_text("2024-03-01 – 2025-08-24")
    pan.press("ArrowRight")
    expect(dates).to_have_text("2024-03-02 – 2025-08-25")
    expect(page.get_by_label("趨勢圖日期")).to_have_value("2025-08-31")
    expect(page.locator(".ctw-selected.ctw-outside")).to_be_visible()
    width = scroller.evaluate("n=>n.scrollWidth")

    def drag(target, distance):
        rect = target.bounding_box()
        x, y = rect["x"] + rect["width"] / 2, rect["y"] + rect["height"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + distance, y, steps=5)
        page.mouse.up()

    drag(pan, -150)
    expect(dates).not_to_have_text("2024-03-02 – 2025-08-25")
    assert width == scroller.evaluate("n=>n.scrollWidth")
    drag(start, -90)
    assert width > scroller.evaluate("n=>n.scrollWidth")
    drag(end, -120)
    assert width < scroller.evaluate("n=>n.scrollWidth")
    interim = dates.text_content()
    page.set_viewport_size({"width": 410, "height": 840})
    page.get_by_role("button", name="logMAR", exact=True).click()
    page.evaluate("chart.update(course); chart.destroy(); window.chart = openChart()")
    expect(dates).to_have_text(interim)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    scroller.hover()
    width = scroller.evaluate("n=>n.scrollWidth")
    page.keyboard.down("Control")
    page.mouse.wheel(0, -100)
    page.keyboard.up("Control")
    expect(dates).not_to_have_text(interim)
    assert width < scroller.evaluate("n=>n.scrollWidth")
    page.get_by_label("趨勢圖日期").select_option("2019-01-02")
    expect(dates).to_contain_text("2019-01-02")
    expect(page.locator(".ctw-selected.ctw-outside")).to_have_count(0)
    scroller.evaluate("n=>n.scrollLeft=n.scrollWidth")
    expect(dates).to_contain_text("2025-08-31")
    page.evaluate("chart.destroy()")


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
            verify_long_course(page, args.preview_dir)
            assert not errors, errors
        finally:
            browser.close()
    print("PASS: glaucoma trend, chart selection, prescriptions, reports and narrow layout")
