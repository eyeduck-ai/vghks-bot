"""Run with python tools/retina_timeline_smoke.py on a machine with Edge and Playwright.

Mount the shipped timeline in a network-disabled tab. The chart, images and
export callback are synthetic and exist only in memory.
"""
from __future__ import annotations

import re
from itertools import pairwise
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "vghks_bot" / "static"
EXAMS = ("Microsonography", "Fundus Color Photo Picture, eac", "FAG")
LABELS = ("OCT", "Color", "FAG")
EYES = ("OD", "OS")
DAYS = ("2024-04-25", "2024-03-28")
IVI_BACKGROUND = "rgb(255, 237, 170)"  # #ffedaa


def _fixture():
    dates = []
    for day in DAYS:
        reports = []
        # Deliver the wrong order on purpose. The timeline should order the columns.
        for exam, name in reversed(list(zip(LABELS, EXAMS, strict=True))):
            report_id = f"{day}-{exam}"
            images = [{"id": f"{report_id}-{eye}-{n}", "mime": "image/png", "eye": eye,
                       "exam": name, "metrics": []} for eye in EYES for n in (1, 2)]
            reports.append({"id": report_id, "name": name, "images": images, "time": "09:00"})
        acuity = [{"id": f"{day}-va-{eye}", "eye": eye, "va": va, "vacc": "0.9"}
                  for eye, va in zip(EYES, ("0.4", "0.6"), strict=True)]
        dates.append({"date": day, "reports": reports, "acuity": acuity})
    events = [{"id": f"{day}-ivi-{eye}", "date": day, "eye": eye,
               "drug": "V" if eye == "OD" else "E2", "sources": ["SOAP"]}
              for day, eye in ((DAYS[0], "OD"), (DAYS[0], "OS"), (DAYS[1], "OD"),
                               ("2024-02-15", "OS"), ("2024-02-01", "OD"))]
    dates[0]["acuity"][1]["vacc"] = ""
    events[0]["warning"] = "合成範例，請核對實打藥物"
    events[3]["warning"] = "合成範例，請核對前次眼別"
    events[0]["evidence"] = [
        {"source": "SOAP", "date": DAYS[0], "eye": "OD", "drug": "V", "recorded": recorded,
         "text": "s/p IVI-V OD 20240425"} for recorded in (DAYS[0], "2024-05-09")]
    notes = [{"type": "SOAP", "date": DAYS[0], "text": "DEMO SOAP"},
             {"type": "手術紀錄", "date": DAYS[0], "text": "DEMO Surgery"}]
    return {"mrn": "DEMO1", "start": "2024-03-01", "end": "2024-04-30", "dates": dates, "records": notes,
            "events": events, "reviews": [], "issues": [], "soap": {"date": "", "text": ""}}


def _mount(page, fixture=None):
    page.set_content('<!doctype html><html lang="zh-Hant"><meta charset="utf-8">'
                     '<main><div id="r-content"></div></main></html>')
    for name in ("palette.css", "retina-shell.css", "retina.css", "retina-gallery.css",
                 "clinical-time-window.css", "retina-trend.css"):
        page.add_style_tag(path=STATIC / name)
    for name in ("clinical-ui.js", "clinical-image-viewer.js", "clinical-timeline.js",
                 "clinical-time-window.js", "retina-trend.js", "retina.js"):
        page.add_script_tag(path=STATIC / name)
    page.evaluate("""view => {
        const canvas = document.createElement("canvas");
        const ctx = canvas.getContext("2d");
        for (const day of view.dates) for (const report of day.reports) {
            for (const item of report.images) {
                [canvas.width,canvas.height] = item.size || [480,240];
                ctx.fillStyle = item.eye === "OD" ? "#193751" : "#53282B";
                ctx.fillRect(0, 0, canvas.width, canvas.height);
                ctx.fillStyle = "white";
                ctx.font = "24px sans-serif";
                ctx.fillText(item.id, 24, 120);
                item.url = canvas.toDataURL("image/png");
            }
        }
        window.rejectSave = false;
        window.recordCalls = [];
        const timeline = RetinaTimeline.mount(document.querySelector("#r-content"), view, {
            records: async query=>{
                recordCalls.push(query);
                return window.readDetail(query);
            },
            save: async change => {
                if (window.rejectSave) throw new Error("合成儲存失敗");
                if (change.kind !== "event" || !view.events.some(item=>item.id===change.id))
                    throw new Error("未知的測試事件");
                const events = view.events.map(item => item.id===change.id ? {...item,...change,edited:true} : item);
                view = {...view,events};
                return view;
            },
            exportReport: (selection,details) => { window.chosen = selection; window.summary = details; }
        });
        // These scenarios compare a deliberately filtered period with earlier injections.
        timeline.setRange(view.start,view.end);
        window.timeline=timeline;
        window.caseView=view;
    }""", fixture or _fixture())


def _boxes(locator):
    return locator.evaluate_all("""nodes => nodes.map(node => {
        const {left, right, top, bottom, width} = node.getBoundingClientRect();
        return {left, right, top, bottom, width, eye: node.dataset.eye};
    })""")


def _schema(eyes):
    return [("OCT", side) for side in eyes] + [("Color", "Color")] + [("FAG", side) for side in eyes]


def _columns(page, eyes=EYES):
    columns = _schema(eyes)
    expect(page.locator('.rt-eyes [aria-pressed="true"]')).to_have_text(
        "OU" if len(eyes) == 2 else eyes[0])
    for eye in EYES:
        expect(page.locator(f'.rt-notices button[data-eye="{eye}"]')).to_have_count(int(eye in eyes))
    heads = page.locator(".rt-column-head[data-eye]")
    expect(heads).to_have_count(len(columns))
    for index, (name, _) in enumerate(columns):
        expect(heads.nth(index)).to_contain_text(name)
    positions = _boxes(page.locator(".rt-column"))
    expected = [side for _, side in columns]
    assert [r["eye"] for r in positions] == expected, positions
    assert all(a["right"] <= b["left"] + 1 for a, b in pairwise(positions)), positions
    for date in DAYS:
        row = page.locator(f'.rt-day[data-date="{date}"]')
        cells = row.locator(".rt-exam[data-eye]")
        boxes = _boxes(cells)
        assert [r["eye"] for r in boxes] == expected
        assert max(r["top"] for r in boxes) - min(r["top"] for r in boxes) < 3, boxes
        for i, (head, cell) in enumerate(zip(positions, boxes, strict=True)):
            assert abs(head["left"] - cell["left"]) < 3, (head, cell)
            assert abs(head["right"] - cell["right"]) < 3, (head, cell)
            label, side = columns[i]
            eye = side if side != "Color" else eyes[0]
            expect(cells.nth(i).locator('input[data-kind="images"]')).to_have_attribute(
                "data-item", f"{date}-{label}-{eye}-1")
        acuity = _boxes(row.locator(".rt-acuity[data-eye]"))
        ivis = _boxes(row.locator(".rt-injection"))
        for datum in acuity + ivis:
            matching = [cell for cell in boxes if cell["eye"] == datum["eye"]]
            assert any(abs(datum["left"] - cell["left"]) < 2 for cell in matching), datum
        assert len(acuity) == 2 * len(eyes)
        assert all(va["bottom"] <= boxes[0]["top"] + 1 for va in acuity)
        assert all(note["top"] >= boxes[0]["bottom"] - 1 for note in ivis)
        for eye in EYES:
            for kind, field in (("acuity", "va"), ("events", "ivi")):
                control = row.locator(f'input[data-kind="{kind}"][data-item="{date}-{field}-{eye}"]')
                exists = eye in eyes and (kind == "acuity" or eye == "OD" or date == DAYS[0])
                expect(control).to_have_count(2 if exists else 0)
        if date == DAYS[0]:
            for eye, weeks, number in (("OD", 4, 3), ("OS", 10, 2)):
                if eye in eyes:
                    event = row.locator(f'.rt-injection[data-eye="{eye}"]').first
                    expect(event).to_contain_text(f"距前針 {weeks} 週")
                    expect(event.locator(".rt-number")).to_have_text(f"#{number}")


def _export(page):
    page.evaluate("window.chosen = null")
    page.locator(".rt-export .rt-primary").click()
    page.wait_for_function("!!window.chosen")
    assert page.evaluate("!!window.summary.summary && !!window.summary.summaryLines.length")
    return page.evaluate("window.chosen")


def _assert_export(page, images, acuity=(), events=()):
    selected = _export(page)
    for kind, expected in (("images", images), ("acuity", acuity), ("events", events)):
        # Compare raw counts too. A shared OU item or a mirrored IVI must export only once.
        assert sorted(selected[kind]) == sorted(expected), (kind, selected)


def _clear(page):
    page.get_by_role("button", name="取消勾選", exact=True).click()
    expect(page.locator(".rt-day input:checked, .rt-column-check:checked")).to_have_count(0)


def _image_ids(exam, eyes=EYES, dates=DAYS):
    return [f"{day}-{exam}-{eye}-{n}" for day in dates for eye in eyes for n in (1, 2)]


def _column_selection(page):
    checks = page.locator(".rt-column input.rt-column-check:enabled:visible")
    expect(checks).to_have_count(2)
    for index in range(2):
        expect(checks.nth(index)).to_be_checked()
    acuity = [f"{day}-va-{eye}" for day in DAYS for eye in EYES]
    events = [f"{DAYS[0]}-ivi-OD", f"{DAYS[0]}-ivi-OS", f"{DAYS[1]}-ivi-OD"]
    _assert_export(page, _image_ids("OCT"), acuity, events)
    fold = page.locator(".rt-day").last.locator(".rt-fold-date")
    fold.click()
    _assert_export(page, _image_ids("OCT", dates=DAYS[:1]), acuity[:2], events[:2])
    fold.click()
    checks.first.uncheck()
    # Returning to OU after filtering must not restore explicitly removed photos.
    for eye in ("OS", "OU"):
        page.locator(".rt-eyes").get_by_text(eye, exact=True).click()
    _assert_export(page, _image_ids("OCT", ("OS",)), acuity, events)
    _clear(page)
    checks.first.check()
    _assert_export(page, _image_ids("OCT", ("OD",)))
    page.locator('.rt-day .rt-exam[data-eye="OD"] input[data-kind="images"]').first.uncheck()
    assert checks.first.evaluate("el => el.indeterminate")
    expect(checks.last).not_to_be_checked()
    checks.first.check()
    _assert_export(page, _image_ids("OCT", ("OD",)))
    _clear(page)
    fold.click()
    checks.first.check()
    _assert_export(page, _image_ids("OCT", ("OD",), DAYS[:1]))
    fold.click()
    _clear(page)
    page.get_by_text("展開所有欄", exact=True).click()
    expect(page.get_by_role("button", name="展開所有欄", exact=True)).to_be_disabled()
    expect(checks).to_have_count(5)
    expect(page.locator(".rt-export .rt-primary")).to_be_disabled()
    page.locator(".rt-navigate select").select_option(index=3)
    checks.nth(2).check()
    _assert_export(page, _image_ids("Color"))
    page.get_by_role("button", name="全選目前範圍", exact=True).click()
    _assert_export(page, [item for exam in LABELS for item in _image_ids(exam)], acuity, events)
    _clear(page)
    page.locator(".rt-navigate select").select_option(index=1)


def _date_rail(page):
    row = page.locator(".rt-day").first
    width = row.locator(".rt-rail").bounding_box()["width"]
    assert 125 <= width <= 132, width
    assert page.locator(".rt-navigate").bounding_box()["width"] == width
    assert page.locator(".rt-navigate, .rt-rail").evaluate_all("""rails => rails.every(rail => {
        const bounds = rail.getBoundingClientRect();
        return [...rail.querySelectorAll("button,select,.rt-check,span")].every(el => {
            const box = el.getBoundingClientRect();
            return box.left >= bounds.left && box.right <= bounds.right && el.scrollWidth <= el.clientWidth + 1;
        });
    })""")
    date = _boxes(row.locator(".rt-date > *"))
    assert date[0]["right"] <= date[1]["left"] and abs(date[0]["top"] - date[1]["top"]) <= 1, date
    # Both photos should gain half the width freed from the old date column.
    photos = row.locator(".rt-view img")
    expect(photos).to_have_count(2)
    before, after = page.locator(".rt-timeline").evaluate("""timeline => {
        const widths = () => [...timeline.querySelectorAll(".rt-day:first-child .rt-view img")]
            .map(img => img.getBoundingClientRect().width);
        timeline.style.setProperty("--rt-rail","clamp(156px,12cqw,168px)");
        const before = widths();
        timeline.style.removeProperty("--rt-rail");
        return [before, widths()];
    }""")
    assert len(after) == 2 and all(new >= old + 12 for old, new in zip(before, after, strict=True)), (before, after)


def _default_view(page):
    heads = page.locator(".rt-column-head")
    assert heads.evaluate_all("els=>els.map(el=>el.ariaExpanded)") == ["true", "true", "false", "false", "false"]
    row = page.locator(".rt-day").first
    _date_rail(page)
    expect(row.locator(".rt-exam")).to_have_count(2)
    expect(page.get_by_text("最新 SOAP", exact=True)).to_have_count(0)
    expect(row.locator('.rt-acuity[data-eye="OD"]')).to_contain_text("VA 0.4")
    expect(row.locator('.rt-acuity[data-eye="OS"]')).not_to_contain_text("VAcC")
    for eye in EYES:
        va = row.locator(f'.rt-acuity[data-eye="{eye}"]')
        expect(va).not_to_contain_text(re.compile("OD|OS|右眼|左眼"))
        expect(va.locator("input")).to_have_attribute("aria-label", re.compile(eye))
    expect(row.locator(".rt-acuity .rt-intervals")).to_have_count(0)
    expect(row.locator(".rt-injection").first).to_contain_text("距首針")
    row.get_by_text("當日 SOAP", exact=True).click()
    expect(page.locator("dialog.rt-modal")).to_contain_text("DEMO SOAP")
    expect(page.locator("dialog.rt-modal")).not_to_contain_text("DEMO Surgery")
    page.get_by_role("button", name="關閉", exact=True).click()
    od = row.locator('.rt-injection[data-eye="OD"]')
    os = row.locator('.rt-injection[data-eye="OS"]')
    # All injections share the same yellow, regardless of eye or warning source.
    previous_od = page.locator('.rt-day').nth(1).locator('.rt-injection[data-eye="OD"]')
    expect(od.locator(".rt-ivi-line .rt-ivi-warning")).to_have_attribute("title", re.compile("核對本次注射"))
    expect(os.locator(".rt-intervals .rt-ivi-warning")).to_have_attribute("title", re.compile("核對前針"))
    expect(previous_od.locator(".rt-ivi-warning")).to_have_count(0)
    for event in (od, os, previous_od):
        expect(event).to_have_css("background-color", IVI_BACKGROUND)
    edit = od.locator(".rt-edit-ivi")
    edit.hover()
    expect(edit).to_have_css("text-decoration-line", "none")
    expect(edit).to_have_attribute("aria-label", re.compile("查看來源與編修"))
    expect(od).not_to_contain_text("合成範例")
    table = page.locator("dialog[open] .rt-day-evidence")
    for button in (edit, od.locator(".rt-ivi-warning")):
        button.click()
        expect(table.locator("tbody th")).to_have_text(["SOAP 病歷", "藥囑", "手術紀錄"])
        expect(table).to_contain_text("同一記載見於 2 次門診")
        expect(table).to_contain_text(DAYS[0])
        page.get_by_role("button", name="關閉", exact=True).click()
    os.locator(".rt-intervals .rt-ivi-warning").click()
    expect(table).to_contain_text("2024-02-15")
    page.get_by_role("button", name="關閉", exact=True).click()
    collapse = row.get_by_role("button", name=f"收合 {DAYS[0]}", exact=True)
    expect(collapse).to_have_attribute("title", f"收合 {DAYS[0]}")
    expect(collapse).to_have_attribute("aria-expanded", "true")
    expect(collapse).to_have_text("")
    collapse.press("Enter")
    expect(row.locator(".rt-photo")).to_have_count(0)
    assert 10 <= row.bounding_box()["height"] <= 46
    reopen = row.get_by_role("button", name=f"展開 {DAYS[0]}", exact=True)
    expect(reopen).to_be_focused()
    expect(reopen).to_have_attribute("title", f"展開 {DAYS[0]}")
    expect(reopen).to_have_attribute("aria-expanded", "false")
    expect(reopen).to_have_text(DAYS[0])
    reopen.press("Space")
    expect(collapse).to_be_focused()
    expect(row.locator(".rt-photo")).to_have_count(2)
    collapse.click()
    reveal = page.locator(".rt-filter").get_by_role("button", name="展開所有日期")
    reveal.click()
    expect(reveal).to_have_count(0)
    expect(row.locator(".rt-photo")).to_have_count(2)


def _settings(page):
    panel = page.locator(".rt-settings")
    button = page.get_by_role("button", name="顯示設定")
    if not panel.is_visible():
        button.click()
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(panel).to_be_visible()
    return panel


def _display_controls(page):
    bar = page.locator(".rt-export")
    expect(bar).to_be_visible()
    export, header = _boxes(bar)[0], _boxes(page.locator(".rt-column"))[0]
    assert export["bottom"] <= header["top"] + 1, (export, header)
    expect(page.locator(".rt-settings")).to_be_hidden()
    panel = _settings(page)
    for name in ("VA", "IVI", "距首針", "距前針"):
        expect(panel.get_by_role("checkbox", name=name, exact=True)).to_be_checked()
    expect(panel.get_by_role("button", name="新到舊", exact=True)).to_be_visible()
    page.get_by_role("tab", name="影像時間軸").click()
    expect(panel).to_be_hidden()
    _settings(page).get_by_role("checkbox", name="VA", exact=True).press("Escape")
    expect(panel).to_be_hidden()
    expect(page.get_by_role("button", name="顯示設定")).to_be_focused()

    _settings(page)
    for name, selector in (("VA", ".rt-acuity"), ("IVI", ".rt-injection")):
        items = page.locator(selector)
        original = items.count()
        assert original > 0
        checkbox = panel.get_by_role("checkbox", name=name, exact=True)
        checkbox.click()
        expect(items).to_have_count(0)
        checkbox.click()
        expect(items).to_have_count(original)
    for name in ("距首針", "距前針"):
        event = page.locator(".rt-injection").first
        checkbox = panel.get_by_role("checkbox", name=name, exact=True)
        checkbox.click()
        expect(event).not_to_contain_text(name)
        expect(event.locator(".rt-number")).to_have_text("#3")
        checkbox.click()
        expect(event).to_contain_text(name)
    rail = page.locator(".rt-rail").first
    panel.get_by_label("指定基準日", exact=True).fill("2024-02-29")
    expect(rail).to_contain_text("距基準 8 週")
    assert "origin" not in _export(page)
    expect(rail).to_contain_text("距基準 8 週")
    _settings(page)
    panel.get_by_role("button", name="清除基準", exact=True).click()
    expect(rail).not_to_contain_text("距基準")
    panel.get_by_role("button", name="顯示日期", exact=True).click()
    expect(page.locator("dialog[open] .rt-date-list input")).to_have_count(len(DAYS))
    page.get_by_role("button", name="關閉", exact=True).click()
    expect(panel).to_be_hidden()


def _injection_layout(page, *, narrow):
    events = page.locator(".rt-day").first.locator(".rt-injection")
    expect(events.first).to_be_visible()
    for event in events.all():
        title, *times = _boxes(event.locator(".rt-edit-ivi, .rt-intervals > *"))
        assert len(times) == 3, times  # Count, weeks since first, weeks since previous.
        if narrow:
            assert min(part["top"] for part in times) >= title["bottom"] - 1, (title, times)
        else:
            times.append(title)
        assert max(part["top"] for part in times) < min(part["bottom"] for part in times), times
    assert events.evaluate_all("els=>els.every(el=>el.scrollWidth<=el.clientWidth+1)")


def _numbering(page):
    view = _fixture()
    # Two same-day events must keep their numbers if the timeline is reversed.
    view["events"].extend([
        {"id": "same-day", "date": DAYS[0], "eye": "OD", "drug": "L"},
        {"id": "excluded", "date": "2024-01-01", "eye": "OD", "drug": "O", "excluded": True},
    ])
    _mount(page, view)
    for order, first in (("新到舊", DAYS[0]), ("舊到新", DAYS[1])):
        expect(page.locator(".rt-day").first).to_have_attribute("data-date", first)
        for key, number in ((f"{DAYS[1]}-ivi-OD", 2), (f"{DAYS[0]}-ivi-OD", 3),
                            ("same-day", 4), (f"{DAYS[0]}-ivi-OS", 2)):
            item = page.locator(f'.rt-injection:has(input[data-item="{key}"])')
            expect(item.locator(".rt-number")).to_have_text(f"#{number}")
        _settings(page).get_by_role("button", name=order, exact=True).click()


def _scroll(page):
    scroller = page.locator(".rt-scroll")
    expect(scroller).to_have_count(1)
    width, full = scroller.evaluate("el => [el.clientWidth, el.scrollWidth]")
    assert full > width > 0, (width, full)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    navigation = page.locator(".rt-navigate").is_visible()
    if navigation:
        page.get_by_role("button", name="下一欄", exact=True).click()
    else:
        scroller.evaluate("el => el.scrollLeft = el.clientWidth")
    page.wait_for_function("""() => {
        const x = document.querySelector('.rt-scroll').scrollLeft;
        return x > 0 && x === document.querySelector('.rt-head-viewport').scrollLeft;
    }""")
    _columns(page)
    if navigation:
        page.get_by_role("button", name="上一欄", exact=True).click()
    else:
        scroller.evaluate("el => el.scrollLeft = 0")
    page.wait_for_function("document.querySelector('.rt-scroll').scrollLeft === 0")
    return full - width


def _single_column(page):
    view = _fixture()
    for day in view["dates"]:
        for report in day["reports"]:
            for item in report["images"]:
                item["size"] = [640, 1200] if item["id"].endswith("-2") else [1600, 440]
    _mount(page, view)
    heads = page.locator(".rt-column-head")
    row = page.locator(".rt-day").first

    def check(eye, count=1):
        expect(row.locator(".rt-exam")).to_have_count(1)
        photos = row.locator(f'.rt-exam[data-eye="{eye}"] .rt-view img')
        expect(photos).to_have_count(count)
        assert photos.evaluate_all("""async images => {
            const rect = el => el.getBoundingClientRect();
            await Promise.all(images.map(img => img.decode()));
            const scroll = document.querySelector(".rt-scroll");
            const head = rect(document.querySelector('.rt-column-head[aria-expanded="true"]'));
            if (scroll.scrollWidth > scroll.clientWidth+1) return false;
            return images.every(img => {
                const rail = rect(img.closest(".rt-day").querySelector(".rt-rail"));
                const cell = rect(img.closest(".rt-exam")), image = rect(img);
                const left = rail.bottom <= cell.top+1 ? rect(scroll).left : rail.right;
                return cell.left >= left-1 && cell.right <= rect(scroll).right+1 &&
                    Math.abs(cell.left-head.left)<1 && Math.abs(cell.right-head.right)<1 &&
                    image.width>0 && image.left>=cell.left && image.right<=cell.right &&
                    getComputedStyle(img).objectFit==="contain";
            });
        }"""), _boxes(photos)

    heads.first.click()
    check("OS")
    row.locator(".rt-next").click()
    check("OS")
    row.locator(".rt-expand").click()
    check("OS", 2)
    page.set_viewport_size({"width": 390, "height": 844})
    check("OS", 2)
    heads.first.click()
    heads.nth(1).click()
    check("OD", 2)
    row.locator(".rt-expand").click()
    check("OD")
    page.set_viewport_size({"width": 1366, "height": 900})
    check("OD")
    heads.nth(1).click()
    page.locator(".rt-eyes button").filter(has_text="OS").click()
    check("OS")


def _toggle_headers(page):
    heads = page.locator(".rt-column-head[data-eye]:visible")
    for index, (_, eye) in enumerate(_schema(EYES)):
        head = heads.nth(index)
        page.locator(".rt-navigate select").select_option(index=index + 1)
        column = page.locator(".rt-column").nth(index)
        width = column.bounding_box()["width"]
        assert head.bounding_box()["width"] == width
        if index == 0:
            check = column.locator(".rt-column-check")
            was_checked = check.is_checked()
            column.locator(".rt-column-pick").click(position={"x": 3, "y": 6})
            assert check.is_checked() != was_checked
            expect(head).to_have_attribute("aria-expanded", "true")
            check.click()
        # A click on the empty top edge should have the same effect as the text.
        column.click(position={"x": width - 4, "y": 4})
        expect(page.get_by_role("button", name="展開所有欄", exact=True)).to_be_enabled()
        expect(heads).to_have_count(5)
        expect(head).to_have_attribute("aria-expanded", "false")
        expect(head).to_be_focused()
        expect(head).to_have_attribute("data-eye", eye)
        assert column.bounding_box()["width"] < width
        expect(column.locator(".rt-column-check:enabled:visible")).to_have_count(0)
        for day in DAYS:
            row = page.locator(f'.rt-day[data-date="{day}"]')
            expect(row.locator(".rt-exam[data-eye]")).to_have_count(4)
        if index == 0:
            page.locator(".rt-open-column").first.click()
        else:
            head.press("Space")
        expect(head).to_have_attribute("aria-expanded", "true")
        expect(head).to_be_focused()
        expect(column.locator(".rt-column-check:enabled:visible")).to_have_count(1)
        expect(page.get_by_role("button", name="展開所有欄", exact=True)).to_be_disabled()
        _columns(page)
    page.locator(".rt-navigate select").select_option(index=1)


def _narrow_headers(page):
    viewport = page.locator(".rt-head-viewport")
    viewport.evaluate("el=>window.scrollBy(0,el.getBoundingClientRect().top + 100)")
    assert abs(viewport.bounding_box()["y"]) < 1
    head = viewport.locator(".rt-column-head").first
    head.press("Enter")
    expect(head).to_have_attribute("aria-expanded", "false")
    head.click(position={"x": 3, "y": 3})
    expect(head).to_have_attribute("aria-expanded", "true")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
    page.evaluate("window.scrollTo(0,0)")


def _wheel_and_shortcuts(page):
    scroller = page.locator(".rt-scroll")
    header = page.locator(".rt-head-viewport")
    header.hover()
    page.mouse.wheel(0, 190)
    page.wait_for_function("document.querySelector('.rt-scroll').scrollLeft > 0")
    assert header.evaluate("el=>el.scrollLeft") == scroller.evaluate("el=>el.scrollLeft")
    page.locator(".rt-shortcuts").first.get_by_text("FAG", exact=True).click()
    page.wait_for_function("""() => {
        const el = document.querySelector('.rt-scroll');
        return el.scrollWidth - el.clientWidth - el.scrollLeft < 2;
    }""")
    page.locator(".rt-shortcuts").first.get_by_text("OCT", exact=True).click()
    page.wait_for_function("document.querySelector('.rt-scroll').scrollLeft === 0")
    page.locator(".rt-view").first.hover()
    page.keyboard.down("Shift")
    page.mouse.wheel(0, 210)
    page.keyboard.up("Shift")
    page.wait_for_function("document.querySelector('.rt-scroll').scrollLeft > 0")
    page.locator(".rt-navigate select").select_option(index=1)


def _shared_scans(page):
    view = _fixture()
    view["dates"][0]["reports"][-1]["images"] = [{"id": "shared", "eye": "OU", "mime": "image/png"}]
    view["dates"][0]["reports"][1]["images"].insert(0, {"id": "unknown", "eye": "", "mime": "image/png"})
    view["events"] = [{"id": "both", "date": DAYS[0], "eye": "OU", "drug": "V"}]
    _mount(page, view)
    row = page.locator(".rt-day").first
    expect(page.locator('.rt-column-head[data-eye="OU"]')).to_have_count(0)
    expect(row.locator('input[data-item="shared"]')).to_have_count(2)
    expect(row.locator('input[data-item="both"]')).to_have_count(2)
    for eye in EYES:
        expect(row.locator(f'.rt-injection[data-eye="{eye}"]')).to_have_css("background-color", IVI_BACKGROUND)
    _clear(page)
    row.locator(".rt-date input").check()
    _assert_export(page, ["shared"], [f"{DAYS[0]}-va-{eye}" for eye in EYES], ["both"])
    page.locator(".rt-eyes").get_by_text("OS", exact=True).click()
    expect(row.locator('input[data-item="shared"]')).to_have_count(1)
    expect(row.locator('input[data-item="both"]')).to_have_count(1)
    row.locator(".rt-shortcuts").get_by_text("Color", exact=True).click()
    expect(row.locator('.rt-exam[data-eye="Color"] input[data-item="unknown"]')).to_have_count(1)


def _eye(page, eye):
    button = page.locator(".rt-eyes").get_by_role("button", name=re.compile(rf"\b{eye}\b"))
    button.click()
    _columns(page, EYES if eye == "OU" else (eye,))


def _selection(page):
    first = page.locator(f'.rt-day[data-date="{DAYS[0]}"] .rt-exam[aria-label="OCT OD"]')
    photo = first.locator(".rt-photo img")
    expect(photo).to_have_count(1)
    photo.scroll_into_view_if_needed()
    photo.evaluate("img => img.decode()")
    assert photo.evaluate("img => img.naturalWidth") == 480
    before = photo.get_attribute("src")
    checkbox = first.locator('input[data-kind="images"]')
    key = checkbox.get_attribute("data-item")
    checkbox.check()
    expect(page.locator(".rt-fold-report")).to_have_count(0)
    expect(first.locator(".rt-report > :first-child")).to_have_class("rt-single")
    # Collapse the whole column via its empty top edge. Explicit choices survive.
    head = page.locator(".rt-column-head").first
    head.click(position={"x": 45, "y": 3})
    expect(photo).to_have_count(0)
    expect(head).to_have_attribute("aria-expanded", "false")
    head.press("Enter")
    expect(checkbox).to_be_checked()
    first.get_by_role("button", name=re.compile("下一張")).click()
    expect(checkbox).not_to_be_checked()
    assert photo.get_attribute("src") != before
    first.get_by_role("button", name=re.compile("上一張")).click()
    expect(checkbox).to_be_checked()
    first.locator(".rt-expand").click()
    expect(first.locator(".rt-expand")).to_be_focused()
    expect(photo).to_have_count(2)
    expect(page.locator(".rt-day .rt-photo img")).to_have_count(12)
    first.locator(".rt-expand").click()
    expect(photo).to_have_count(1)
    expect(checkbox).to_be_checked()
    _eye(page, "OS")
    _eye(page, "OD")
    expect(checkbox).to_be_checked()
    first.get_by_role("button", name=re.compile("下一張")).click()
    expand = page.get_by_role("button", name="展開所有報告", exact=True)
    expand.press("Enter")
    expect(page.locator(".rt-day .rt-photo img")).to_have_count(12)
    expect(page.locator('.rt-day .rt-exam[data-eye="OS"]:visible')).to_have_count(0)
    close = page.get_by_role("button", name="收合所有報告", exact=True)
    expect(close).to_be_focused()
    close.press("Space")
    expect(expand).to_be_focused()
    expect(first.locator(".rt-num")).to_have_text("2 / 2")
    first.get_by_role("button", name=re.compile("上一張")).click()
    _eye(page, "OU")
    expect(checkbox).to_be_checked()
    _assert_export(page, [key])
    _clear(page)
    expect(checkbox).not_to_be_checked()


def _ivi_source_soap(page):
    view = _fixture()
    view["end"] = "2024-05-31"
    injection, _, missing = view["events"][:3]
    later = "2024-05-09"
    evidence = injection["evidence"][0]
    # Two notes from separate visits share the same date. A third note is unrelated.
    view["records"].append({"type": "SOAP", "soap_id": "other", "date": later, "text": "無關門診"})
    view["records"].append({"type": "SOAP", "soap_id": "empty", "date": later, "text": ""})
    notes = [{"type": "SOAP", "soap_id": f"soap-{i}", "date": day,
              "text": f"S: 合成門診 {i}\nO: 完整檢查紀錄 {i}\nA: {evidence['text']}\nP: 處置 {i}"}
             for i, day in enumerate((DAYS[0], later, later))]
    view["records"].extend(notes)
    injection["evidence"] = [dict(evidence, recorded=note["date"], soap_id=note["soap_id"])
                             for note in notes]
    injection["evidence"].append({"source": "藥囑", "date": DAYS[0], "eye": "", "application_eye": "OD",
                                  "billing": "E2", "text": "合成計價藥囑", "recorded": DAYS[0], "soap_id": "soap-0"})
    missing["evidence"] = [dict(evidence, date=DAYS[1], recorded=later, soap_id=key)
                           for key in ("not-in-archive", "empty", "soap-0", "")]
    page.set_viewport_size({"width": 1140, "height": 620})
    _mount(page, view)
    days = page.locator(".rt-day")
    for label, order in (("新到舊", [later, *DAYS]), ("舊到新", [*reversed(DAYS), later])):
        assert days.evaluate_all("rows=>rows.map(r=>r.dataset.date)") == order
        _settings(page).get_by_role("button", name=label, exact=True).click()
    page.keyboard.press("Escape")

    def open_and_return(editor):
        drug = editor.get_by_label("實打藥物", exact=True)
        drug.select_option("E8")
        table = editor.locator(".rt-day-evidence")
        expect(table).to_contain_text("申請 OD")
        order = table.locator("tr").filter(has_text="合成計價藥囑")
        expect(order.locator("button.rt-soap-source")).to_have_attribute("data-soap-id", "soap-0")
        history = table.locator(".rt-ivi-references")
        history.locator("summary").click()
        detail = page.locator("dialog.rt-source-soap[open]")
        for i, note in enumerate(notes):
            link = history.locator(f'button.rt-soap-source[data-soap-id="{note["soap_id"]}"]')
            link.evaluate("el=>el.scrollIntoView({block:'center'})")
            top = link.bounding_box()["y"]
            link.click()
            expect(detail.locator("pre")).to_have_text(note["text"])
            expect(detail.locator("mark")).to_have_text(evidence["text"])
            expect(detail).not_to_contain_text("無關門診")
            if i == 0:
                detail.get_by_role("button", name="返回 IVI 核對", exact=True).click()
            elif i == 1:
                page.keyboard.press("Escape")
            else:
                close = detail.get_by_role("button", name="關閉", exact=True)
                expect(close).to_have_text("×")
                close.click()
            expect(detail).to_have_count(0)
            expect(drug).to_have_value("E8")
            expect(link).to_be_focused()
            assert abs(link.bounding_box()["y"] - top) <= 1

    page.locator(f'.rt-day[data-date="{DAYS[0]}"] .rt-injection[data-eye="OD"] .rt-edit-ivi').click()
    standalone = page.get_by_role("dialog", name="核對 IVI 注射", exact=True)
    open_and_return(standalone)
    standalone.get_by_role("button", name="關閉", exact=True).click()
    page.get_by_role("button", name="核對 IVI", exact=True).click()
    ledger = page.get_by_role("dialog", name="全部 IVI 紀錄", exact=True)
    ledger.locator(f'.rt-ledger-event[data-id="{injection["id"]}"]').click()
    edit = ledger.locator(".rt-ledger-editor")
    open_and_return(edit)
    ledger.locator(f'.rt-ledger-event[data-id="{missing["id"]}"]').click()
    expect(edit.locator(".rt-day-evidence")).to_contain_text(evidence["text"])
    expect(edit.locator("button.rt-soap-source:enabled")).to_have_count(0)
    ledger.get_by_role("button", name="關閉", exact=True).click()


def _ivi_ledger(page):
    view = _fixture()
    od, os = view["events"][:2]
    view["events"].extend([
        {"id": "both", "date": "2024-04-11", "eye": "OU", "drug": "L", "sources": ["SOAP"]},
        {"id": "unknown", "date": DAYS[0], "eye": "", "drug": "O", "sources": ["手術紀錄"]},
    ])
    page.set_viewport_size({"width": 1366, "height": 900})
    _mount(page, view)
    page.get_by_role("button", name="核對 IVI", exact=True).click()
    dialog = page.get_by_role("dialog", name="全部 IVI 紀錄", exact=True)
    dialog.evaluate("node => { window.ledger = node; }")
    rows = dialog.locator(".rt-ledger-row")
    all_dates = sorted({item["date"] for item in view["events"]}, reverse=True)
    expect(dialog.locator(".rt-ledger-date")).to_have_text(all_dates)
    today = dialog.locator(f'.rt-ledger-row[data-date="{DAYS[0]}"]')
    expect(today).to_have_count(1)

    def event(row, eye, key):
        return row.locator(f'.rt-ledger-cell[data-eye="{eye}"] .rt-ledger-event[data-id="{key}"]')

    right = event(today, "OD", od["id"])
    left = event(today, "OS", os["id"])
    expect(right).to_contain_text("Vabysmo")
    expect(left).to_contain_text("Eylea 2 mg")
    expect(event(today, "", "unknown")).to_have_count(1)
    both = dialog.locator('.rt-ledger-row[data-date="2024-04-11"]')
    for side in EYES:
        expect(event(both, side, "both")).to_have_count(1)
    expect(dialog).not_to_contain_text(od["warning"])
    expect(right.locator(".rt-review-warning")).to_contain_text("⚠")
    expect(right).to_have_attribute("title", re.compile(od["warning"]))
    editor = dialog.locator(".rt-ledger-editor")
    expect(editor).not_to_be_visible()
    drug = editor.get_by_label("實打藥物", exact=True)
    exclude = editor.get_by_role("checkbox", name=re.compile("排除"))
    save = editor.get_by_role("button", name="儲存核對結果", exact=True)
    right.click()
    expect(page.locator("dialog[open]")).to_have_count(1)
    expect(editor).to_have_count(1)
    expect(editor).to_contain_text(od["warning"])
    expect(editor.locator(".rt-day-evidence")).to_contain_text("同一記載見於 2 次門診")
    expect(drug).to_have_value("V")
    drug.select_option("E8")
    left.click()
    expect(drug).to_have_value("E2")
    expect(right).to_have_class(re.compile("rt-draft"))
    right.click()
    expect(drug).to_have_value("E8")
    page.evaluate("window.rejectSave = true")
    save.click()
    expect(dialog.get_by_role("alert")).to_contain_text("合成儲存失敗")
    expect(drug).to_have_value("E8")
    page.evaluate("window.rejectSave = false")
    save.click()
    expect(right).to_contain_text("Eylea 8 mg")
    expect(right).not_to_have_class(re.compile("rt-draft"))
    expect(left).to_contain_text("Eylea 2 mg")
    updated = page.locator(f'.rt-day[data-date="{DAYS[0]}"] .rt-injection[data-eye="OD"] .rt-edit-ivi')
    expect(updated).to_contain_text("Eylea 8")

    page.set_viewport_size({"width": 390, "height": 844})
    left.click()
    expect(editor).to_have_count(1)
    expect(editor.get_by_label("施打眼別")).to_have_value("OS")
    expect(drug).to_have_value("E2")
    assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth+1")
    selected = page.locator(f'.rt-day input[data-kind="events"][data-item="{os["id"]}"]')
    expect(selected).to_have_count(1)
    exclude.check()
    save.click()
    expect(selected).to_have_count(0)
    expect(left).to_contain_text("已排除")
    left.click()
    expect(exclude).to_be_checked()
    exclude.uncheck()
    save.click()
    expect(selected).to_have_count(1)
    expect(left).not_to_contain_text("已排除")
    assert dialog.evaluate("d=>d===window.ledger && d.scrollWidth<=d.clientWidth+1")

    # An unsaved OU edit follows the event across columns, but only in this dialog.
    event(both, "OD", "both").click()
    drug.select_option("E2")
    right.click()
    event(both, "OS", "both").click()
    expect(drug).to_have_value("E2")
    close = dialog.get_by_role("button", name="關閉", exact=True)
    close.click()
    page.get_by_role("button", name="2 筆 IVI 待核對", exact=True).click()
    warnings = dialog.get_by_role("checkbox", name="只看有警示的日期")
    expect(warnings).to_be_checked()
    expect(rows).to_have_count(2)
    expect(dialog.locator(".rt-ledger-date")).to_have_text([DAYS[0], "2024-02-15"])
    expect(left).to_be_visible()  # Keep the other eye on the same date for context.
    warnings.uncheck()
    expect(dialog.locator(".rt-ledger-date")).to_have_text(all_dates)
    event(both, "OD", "both").click()
    expect(drug).to_have_value("L")
    close.click()


def _visit_history(page):
    view = _fixture()
    view["records"] = [
        {"date": DAYS[1], "type": "手術紀錄", "text": "前次手術"},
        {"date": DAYS[0], "type": "SOAP", "text": "第一份 SOAP", "attachments": [{"url": "blob:null/note"}]},
        {"date": DAYS[0], "type": "手術紀錄", "text": "第一份手術紀錄"},
        {"date": DAYS[0], "type": "SOAP", "text": "同日另一份 SOAP"},
        {"date": DAYS[0], "type": "手術紀錄", "text": "", "attachments": [{"url": "blob:null/operation"}]},
    ]
    view["issues"] = ["來源缺少一份附件", "一筆手術未提供日期"]
    _mount(page, view)
    tools = page.locator(".rt-tools")
    badge = tools.locator(".rt-ledger-badge")
    expect(badge).to_have_text("2")
    expect(badge).to_have_css("color", "rgb(255, 255, 255)")
    notices = tools.locator(".rt-notices")
    expect(notices).to_have_attribute("aria-label", "區間外另有 IVI")
    expect(notices).not_to_contain_text(re.compile("待核對|資料缺漏|延伸至|2024-|IVI-|針"), use_inner_text=True)
    prior = notices.locator('button[data-direction="before"][data-eye="OS"]')
    expect(prior).to_contain_text("OS", use_inner_text=True)
    expect(prior.locator("svg").first).to_be_visible()
    tip = page.get_by_role("tooltip")
    expect(tip).to_be_hidden()
    prior.focus()
    expect(tip).to_be_visible()
    expect(tip).to_contain_text("2024-02-15")
    expect(tip).to_contain_text("IVI-E2")
    page.keyboard.press("Escape")
    expect(tip).to_be_hidden()
    expect(prior).to_be_focused()
    tools.get_by_role("button", name="清除日期篩選").click()
    expect(notices).to_be_hidden()
    expect(notices.locator("button")).to_have_count(0)
    expect(page.locator('.rt-day[data-date="2024-02-01"]')).to_be_visible()
    issues = tools.get_by_role("button", name="資料缺漏與核對提示（2）", exact=True)
    for width in (1366, 1052, 390, 320):
        page.set_viewport_size({"width": width, "height": 844})
        assert tools.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
        assert badge.evaluate("""el=>{
            const r=el.getBoundingClientRect(), b=el.previousElementSibling.getBoundingClientRect();
            return r.left<b.right && r.right>=b.right && r.top<b.top && r.bottom>b.top &&
                el===document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
        }""")
        expect(issues).to_be_visible()
    issues.click()
    info = page.get_by_role("dialog", name="資料缺漏與核對提示")
    expect(info.locator("li")).to_have_text(view["issues"])
    page.keyboard.press("Escape")
    expect(info).not_to_be_visible()
    tools.get_by_role("button", name="歷次病歷").click()
    history = page.get_by_role("dialog", name="歷次 SOAP 與手術紀錄")
    visits = history.locator(".rt-visit")
    expect(visits.locator("summary strong")).to_have_text(list(DAYS))
    today = visits.first
    expect(today.locator(".rt-visit-labels span")).to_have_text(["SOAP 2 筆", "手術紀錄 2 筆"])
    today.locator("summary").click()
    expect(today.locator("pre")).to_have_text(["第一份 SOAP", "同日另一份 SOAP", "第一份手術紀錄"])
    entries = today.locator(".rt-visit-note")
    expect(entries).to_have_count(4)
    expect(entries.first.locator("a")).to_have_attribute("href", "blob:null/note")
    expect(entries.last.locator("a")).to_have_attribute("href", "blob:null/operation")
    assert history.evaluate("d=>d.scrollWidth<=d.clientWidth+1")
    visits.last.locator("summary").click()
    expect(visits.last.locator("pre")).to_have_text("前次手術")
    page.keyboard.press("Escape")
    page.get_by_role("button", name="當日 SOAP", exact=True).click()
    daily = page.get_by_role("dialog", name=re.compile("當日 SOAP"))
    expect(daily.locator("pre")).to_have_text(["第一份 SOAP", "同日另一份 SOAP"])
    expect(daily.locator("a")).to_have_count(1)
    page.keyboard.press("Escape")
    page.locator(".rt-eyes button").filter(has_text="OS").click()
    expect(badge).to_have_text("1")
    badge.click()
    expect(page.locator(".rt-ledger-date")).to_have_text(["2024-02-15"])
    page.keyboard.press("Escape")
    view["issues"] = []
    view["events"] = [event for event in view["events"] if not event.get("warning")]
    _mount(page, view)
    expect(badge).to_have_count(0)
    expect(tools.locator(".rt-data-info")).to_have_count(0)


def _review_decisions(page):
    view = _fixture()
    view["reviews"] = [
        {"date": DAYS[0], "application_status": "完成", "processing_status": "上傳完成",
         "status": "部分同意", "eye": "OD", "drug": "V", "text": "申請原文",
         "approvals": [{"drug": "E8", "count": 2, "unit": "針"},
                       {"drug": "L", "count": 3, "unit": ""},
                       {"drug": "V", "count": None, "unit": ""}]},
        {"date": DAYS[1], "application_status": "完成", "status": "審查中", "drug": "E2", "approvals": []},
    ]
    _mount(page, view)
    count = page.locator(".rt-injection").count()
    show = page.get_by_role("button", name="事審記錄", exact=True)
    show.click()
    modal = page.get_by_role("dialog", name="事審記錄")
    decisions = modal.locator(".rt-review")
    expect(decisions.locator(".rt-decision")).to_have_text(["部分同意", "審查中"])
    expect(decisions.first.locator("summary")).to_contain_text("上傳完成")
    expect(decisions.first.locator(".rt-review-drug")).to_have_text(["Eylea 8 mg", "Lucentis", "Vabysmo"])
    expect(decisions.last.locator(".rt-review-drug")).to_have_count(0)
    amounts = modal.locator(".rt-review-count")
    expect(amounts).to_have_text(["2針", "3支", "未提供"])
    expect(modal.get_by_role("checkbox")).to_have_count(0)
    decisions.first.locator("summary").click()
    expect(decisions.first.locator("pre")).to_have_text("申請原文")
    modal.get_by_role("button", name="關閉", exact=True).click()
    show.click()
    expect(amounts.nth(1)).to_have_text("3支")
    expect(page.locator(".rt-injection")).to_have_count(count)
    assert modal.evaluate("d=>d.scrollWidth<=d.clientWidth+1")
    modal.get_by_role("button", name="關閉", exact=True).click()


def _trend_navigation(page):
    view = _fixture()
    day = "2024-04-12"
    view["dates"].append({"date": day, "reports": [], "acuity": [{"id": "va-only", "eye": "OD", "va": "0.6"}]})
    _mount(page, view)
    target = page.locator(f'.rt-day[data-date="{day}"]')
    target.locator('input[data-item="va-only"]').uncheck()
    settings = _settings(page)
    settings.get_by_role("checkbox", name="VA", exact=True).uncheck()
    settings.get_by_role("checkbox", name="只看有報告的日期").check()
    expect(target).to_have_count(0)
    page.get_by_role("tab", name="趨勢圖").click()
    page.get_by_label("趨勢圖日期").select_option(day)
    page.get_by_role("button", name="查看當日時間軸").click()
    expect(target.locator(".rt-fold-date")).to_be_focused()
    expect(target.locator(".rt-acuity")).to_contain_text("VA 0.6")
    expect(target.locator('input[data-item="va-only"]')).not_to_be_checked()
    assert target.evaluate("""row => row.getBoundingClientRect().top >=
        document.querySelector('.rt-head-viewport').getBoundingClientRect().bottom - 1""")


def _incremental(page):
    _mount(page)
    latest = page.locator(".rt-day").first
    latest.locator('.rt-exam[data-eye="OD"] .rt-next').click()
    selected = latest.locator('.rt-exam[data-eye="OD"] input[data-kind=images]')
    selected.uncheck()
    page.evaluate("""() => {
      const [a,b]=document.querySelectorAll(".rt-day");
      window.latest=a;
      window.thumbnail=a.querySelector(".rt-view img");
      const next=structuredClone(caseView);
      next.dates.find(d=>d.date===b.dataset.date).acuity[0].va="0.09";
      timeline.update(next);
      if (!a.isConnected || b.isConnected || !thumbnail.isConnected)
        throw Error("Only a modified date should be rebuilt");
      window.caseView=next;
    }""")
    expect(page.locator(".rt-day").last).to_contain_text("VA 0.09")
    expect(selected).not_to_be_checked()
    page.get_by_role("tab", name="趨勢圖").click()
    page.evaluate("""() => {
      const before=document.querySelector(".rt-day:last-child");
      caseView.dates.find(d=>d.date===before.dataset.date).acuity[0].va="0.32";
      timeline.update(caseView);
      if (!before.isConnected || !before.textContent.includes("VA 0.09"))
        throw Error("Hidden timeline was rebuilt");
    }""")
    page.get_by_role("tab", name="影像時間軸").click()
    expect(page.locator(".rt-day").last).to_contain_text("VA 0.32")
    assert page.evaluate("latest.isConnected && thumbnail.isConnected")
    # A late historical result updates IVI counts without widening the chosen display or export.
    page.evaluate("""() => {
      caseView.dates.push({date:"2024-02-17",acuity:[{id:"old-va",eye:"OD",va:"0.13"}],reports:[]});
      caseView.events.push({id:"earlier",date:"2024-02-17",eye:"OD",drug:"E2"});
      timeline.update(caseView);
    }""")
    old_day = page.locator('.rt-day[data-date="2024-02-17"]')
    expect(old_day).to_have_count(0)
    prior = page.locator('.rt-notices button[data-direction="before"][data-eye="OD"]')
    tip = page.get_by_role("tooltip")
    prior.hover()
    expect(tip).to_be_visible()
    for detail in ("OD 右眼", "區間前共 2 針", "2024-02-17", "IVI-E2", "點擊延伸至前次"):
        expect(tip).to_contain_text(detail)
    page.mouse.move(0, 0)
    expect(tip).to_be_hidden()
    selected_items = _export(page)
    assert "old-va" not in selected_items["acuity"] and "earlier" not in selected_items["events"]
    expect(latest.locator('.rt-injection[data-eye="OD"] .rt-number')).to_have_text("#4")
    expect(selected).not_to_be_checked()
    expect(latest.locator('.rt-exam[data-eye="OD"] .rt-num')).to_contain_text("2 / 2")
    prior.click()
    expect(old_day).to_contain_text("VA 0.13")
    page.mouse.move(0, 0)
    prior.hover()
    for detail in ("2024-02-01", "IVI-V", "區間前共 1 針"):
        expect(tip).to_contain_text(detail)
    expect(selected).not_to_be_checked()
    # Exercise viewport mounting, keyboard/pager state and offscreen selections.
    page.evaluate("""() => {
      const report=caseView.dates[0].reports.find(r=>r.name==="Microsonography");
      const dates=Array.from({length:90},(_,i)=>({
        date:new Date(Date.UTC(2024,0,1+i)).toISOString().slice(0,10),acuity:[],
        reports:[{...report,id:"rep"+i,images:report.images.map(x=>({...x,id:i+"-"+x.id}))}]
      }));
      timeline.update({...caseView,dates,records:[],events:[]});
      timeline.setRange("","");
      scrollTo(0,0);
    }""")
    expect(page.locator(".rt-day")).to_have_count(90)
    expect(latest.locator(".rt-exam .rt-view")).to_have_count(2)
    assert page.locator(".rt-view").count() < 50
    latest.locator('.rt-exam[data-eye="OD"] .rt-next').click()
    selected.uncheck()
    selected.blur()  # A focused control must stay mounted even when scrolled away.
    page.locator(".rt-day").last.scroll_into_view_if_needed()
    expect(page.locator(".rt-day").last.locator(".rt-view")).to_have_count(2)
    expect(latest.locator(".rt-view")).to_have_count(0)
    page.evaluate("scrollTo(0,0)")
    expect(latest.locator('.rt-exam[data-eye="OD"] .rt-num')).to_contain_text("2 / 2")
    expect(selected).not_to_be_checked()
    page.locator(".rt-export .rt-primary").click()
    assert page.evaluate("chosen.images.length") == 90 * 4 - 1


def _lazy_records(page):
    view = _fixture()
    view["records"] = [{"date": DAYS[0], "type": "SOAP", "soap_id": "soap-0", "lazy": True}]
    view["events"][0].update(lazy_evidence=True, evidence=[])
    view["dates"][0]["reports"][-1]["has_history"] = True
    _mount(page, view)
    page.evaluate("""() => {
      window.readDetail=query=>{
        if (query.report_id) return {history:[{revision:1,superseded:"2024-05-01",
          report:{text:"先前報告",images:[caseView.dates[0].reports[0].images[0]]}}]};
        const date="2024-04-25",text="s/p IVI-V OD 20240425",soap_id="soap-0";
        if (query.event_id) return {evidence:[{source:"SOAP",date,recorded:date,eye:"OD",drug:"V",text,soap_id}]};
        return {records:[{type:"SOAP",date,text,soap_id}]};
      };
    }""")
    page.get_by_role("button", name="歷次病歷", exact=True).click()
    assert page.evaluate("recordCalls.length") == 0
    page.locator(".rt-visit summary").first.click()
    expect(page.locator(".rt-visit pre")).to_contain_text("IVI-V")
    page.keyboard.press("Escape")
    assert page.evaluate("recordCalls") == [{"date": DAYS[0]}]
    page.locator(".rt-edit-ivi").first.click()
    page.locator(".rt-soap-source").first.click()
    expect(page.locator(".rt-source-soap mark")).to_contain_text("IVI-V")
    assert page.evaluate("recordCalls.at(-1)") == {"date": DAYS[0], "soap_id": "soap-0"}
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    page.get_by_text("歷史版本", exact=True).first.click()
    prior = page.locator("dialog[open] .rt-details")
    prior.locator("summary").click()
    expect(prior).to_contain_text("先前報告")
    expect(prior.locator("img")).to_have_count(1)
    expect(prior.locator("input")).to_have_count(0)
    page.keyboard.press("Escape")


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        try:
            context = browser.new_context(offline=True, service_workers="block",
                                          viewport={"width": 1366, "height": 900})
            blocked = []

            def block(route):
                blocked.append(route.request.resource_type)
                route.abort()

            context.route("**/*", block)
            page = context.new_page()
            page.set_default_timeout(5000)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            _single_column(page)
            _mount(page)
            _display_controls(page)
            _default_view(page)
            _injection_layout(page, narrow=False)
            _column_selection(page)
            _columns(page)
            overflow = _scroll(page)
            _wheel_and_shortcuts(page)
            _toggle_headers(page)
            _selection(page)
            page.set_viewport_size({"width": 390, "height": 844})
            _columns(page)
            _injection_layout(page, narrow=True)
            narrow = _scroll(page)
            _narrow_headers(page)
            _eye(page, "OS")
            _eye(page, "OU")
            _shared_scans(page)
            _numbering(page)
            _review_decisions(page)
            _ivi_ledger(page)
            _ivi_source_soap(page)
            _visit_history(page)
            page.set_viewport_size({"width": 1366, "height": 900})
            _trend_navigation(page)
            _incremental(page)
            _lazy_records(page)
            assert not errors and not blocked, (errors, blocked)
        finally:
            browser.close()
    print("PASS: single-column fit, display settings, compact VA, IVI layout, counts and evidence, SOAP, OU, Color, "
          "default and column exports, "
          f"scroll range {overflow}px desktop / {narrow}px mobile")


if __name__ == "__main__":
    main()
