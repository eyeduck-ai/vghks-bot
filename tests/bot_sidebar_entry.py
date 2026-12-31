"""Browser regression for workspace navigation, patient rails and task history."""
import argparse
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit

NAVY = "rgb(38, 56, 80)"
WHITE = "rgb(255, 255, 255)"
CANVAS = "rgb(241, 243, 245)"
CURRENT_PATIENT = "rgb(223, 233, 245)"
ACTIVITY_MRNS = [f"ACT{i:04d}" for i in range(1, 7)]


def check_activity(page):
    """Distinguish six identically titled analyses and find a member outside the preview."""
    from playwright.sync_api import expect

    page.locator('[data-page="tasks"]').click()
    query = page.locator("#taskQuery")
    query.fill("ACT000")
    rows = page.locator("#taskList .activity-root")
    expect(rows).to_have_count(7)
    expect(rows.locator(".activity-title")).to_have_text(["白內障術前分析"] * 7)
    badges = rows.locator(".patient-mrn-copy")
    expect(badges).to_have_count(6)
    assert sorted(badges.all_text_contents()) == ACTIVITY_MRNS
    assert rows.evaluate_all("""rows => rows.every(row =>
        row.scrollWidth <= row.clientWidth + 1 && row.getBoundingClientRect().right <= innerWidth)""")
    query.fill(ACTIVITY_MRNS[-1])
    expect(rows).to_have_count(2)
    expect(badges).to_have_text(ACTIVITY_MRNS[-1])
    expect(rows.locator(".activity-label").filter(has_text="6 位病人")).to_be_visible()
    page.locator('[data-page="patients"]').click()


def check_navigation(page, active):
    """Check the main sidebar across tools and viewport sizes."""
    from playwright.sync_api import expect

    sidebar = page.locator("#featureSidebar")
    expect(sidebar).to_be_visible()
    expect(sidebar).to_have_css("background-color", NAVY)
    expect(page.locator("html")).to_have_css("background-color", CANVAS)
    selected = sidebar.locator(".workspace-nav-button.active")
    expect(selected).to_have_attribute("aria-current", "page")
    expect(selected).to_have_attribute("data-page" if active == "patients" else "data-tool", active)
    expect(selected).to_have_css("background-color", WHITE)
    expect(selected).to_have_css("color", NAVY)
    expect(sidebar.locator(".workspace-nav-button:not(.active)").first).to_have_css("color", WHITE)


def check_current_patient(row):
    from playwright.sync_api import expect

    expect(row).to_have_css("background-color", CURRENT_PATIENT)
    expect(row).to_have_css("box-shadow", f"{NAVY} 3px 0px 0px 0px inset")


def check_toggle_contrast(button):
    # The hovered and keyboard-focused arrows may use different shades.
    contrast = button.evaluate("""el=>{
        const style=getComputedStyle(el);
        const luminance=color=>{
            const rgb=color.match(/[0-9.]+/g).map(Number);
            if (rgb.length!==3) throw Error("Expected an opaque sidebar control: "+color);
            const [r,g,b]=rgb.map(v=>v/255).map(v=>v<=.04045 ? v/12.92 : ((v+.055)/1.055)**2.4);
            return .2126*r+.7152*g+.0722*b;
        };
        return (luminance(style.color)+.05)/(luminance(style.backgroundColor)+.05);
    }""")
    assert contrast >= 4.5, (button, contrast)


def check_strip(page, container, button, panel, next_panel, *, mobile=False):
    from playwright.sync_api import expect

    expand, collapse = container.locator(button[0]), container.locator(button[1])
    rail = container.locator(panel)
    expect(rail).to_be_visible()
    if panel == "#featureSidebar":
        check_toggle_contrast(collapse)
    for edge in (0.05, 0.95):
        collapse.click()
        expect(rail).to_be_hidden()
        expect(expand).to_have_attribute("aria-expanded", "false")
        expect(expand).to_be_focused()
        expand.scroll_into_view_if_needed()
        if panel == "#featureSidebar":
            check_toggle_contrast(expand)
        box = expand.bounding_box()
        content = container.locator(next_panel).bounding_box()
        if mobile:
            assert box["width"] >= page.viewport_size["width"] * 0.78, box
            assert box["height"] >= 44, box
        else:
            expected_width = expand.evaluate("node=>matchMedia('(pointer:coarse)').matches ? 32 : 16")
            assert box["width"] == expected_width and box["height"] >= 250, box
            assert box["x"] + box["width"] <= content["x"] + 1, (box, content)
        # Use the actual top and bottom of the reserved gutter, far from the arrow.
        top, bottom = max(0, box["y"]), min(page.viewport_size["height"], box["y"] + box["height"])
        x = box["x"] + box["width"] * (edge if mobile else .5)
        y = top + (bottom - top) * (.5 if mobile else edge)
        if page.evaluate("navigator.maxTouchPoints"):
            page.touchscreen.tap(x, y)
        else:
            page.mouse.click(x, y)
        expect(rail).to_be_visible()
        expect(collapse).to_be_focused()
    collapse.press("Enter")
    expect(rail).to_be_hidden()
    expand.press("Space")
    expect(rail).to_be_visible()


def check_scrolled(page, surface, collapse, expand):
    from playwright.sync_api import expect

    # Force a long chart even while the synthetic first report is still loading.
    surface.evaluate("el=>el.style.minHeight='250vh'")
    collapse.click()
    top = expand.evaluate("""el=>{
        window.scrollTo(0, innerHeight);
        const rect=el.getBoundingClientRect();
        return [scrollY, rect.top, rect.height, innerHeight];
    }""")
    assert top[0] > 100 and top[1] == 0 and top[2] == top[3], top
    box = expand.bounding_box()
    page.mouse.click(box["x"] + 3, box["y"] + 10)
    expect(collapse).to_have_attribute("aria-expanded", "true")
    assert collapse.evaluate("el=>scrollY") > 100
    surface.evaluate("el=>{el.style.minHeight='';window.scrollTo(0,0)}")


def check_cataract_handoff(page):
    """The first checked patient gets focus, but the entire worklist must be fetched."""
    from playwright.sync_api import expect

    first = page.locator(".review-handoff-check:checked").get_attribute("data-mrn")
    page.locator(".review-patient-row.is-selected .review-handoff-check").check()
    expect(page.locator("#reviewSelectionCount")).to_have_text("已選 2 位")
    extra = page.locator(".review-handoff-check:not(:checked)").first.get_attribute("data-mrn")
    page.locator("#reviewHandoffSelected").click()
    page.locator("#handoffModule").select_option("cataract")
    page.locator("#handoffOpen").click()
    pane = page.frame_locator("#cataractFrame")
    current = pane.locator('.cataract-patient[aria-current="true"]')
    expect(current).to_have_attribute("data-patient-mrn", first)
    status = pane.locator(".cataract-patient-status")
    expect(status).to_have_text(["已保存"] * 2, timeout=15000)
    expect(current).to_have_attribute("data-patient-mrn", first)
    source = page.locator("#cataractFrame").get_attribute("src")

    page.locator('[data-tool="review"]').click()
    expect(page.locator("#reviewSelectionCount")).to_have_text("已選 2 位")
    page.locator("#reviewSelectionClear").click()
    page.locator(f'.review-handoff-check[data-mrn="{extra}"]').check()
    page.locator("#reviewHandoffSelected").click()
    page.locator("#handoffModule").select_option("cataract")
    with page.expect_response("**/tools/handoff") as saved:
        page.locator("#handoffAdd").click()
    assert saved.value.ok and saved.value.request.post_data_json["mrns"] == [extra]
    cohort = saved.value.json()["cohort"]["id"]
    expect(page.locator("#handoffDialog")).to_be_hidden()
    page.wait_for_function("""async id => {
        const state = await api("/analysis/cataract/status", {cohort_id:id});
        return state.members.length === 3 && state.ready;
    }""", arg=cohort, polling=250, timeout=15000)
    check_navigation(page, "review")
    page.locator('[data-tool="cataract"]').click()
    expect(status).to_have_text(["已保存"] * 3)
    expect(current).to_have_attribute("data-patient-mrn", first)

    # Repeat the open path with the existing frame and two more unprocessed patients.
    page.locator('[data-tool="review"]').click()
    page.locator("#reviewSelectionClear").click()
    checks = page.locator(".review-handoff-check")
    focus = checks.nth(4).get_attribute("data-mrn")
    checks.nth(4).check()
    checks.nth(3).check()
    page.locator("#reviewHandoffSelected").click()
    page.locator("#handoffModule").select_option("cataract")
    page.locator("#handoffOpen").click()
    expect(current).to_have_attribute("data-patient-mrn", focus)
    expect(status).to_have_text(["已保存"] * 5, timeout=15000)
    expect(page.locator("#cataractFrame")).to_have_attribute("src", source)


def browser_test(preview):
    from playwright.sync_api import expect, sync_playwright

    url = sys.stdin.read().strip()
    assert urlsplit(url).hostname == "127.0.0.1"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        try:
            for width, height, touch in ((1440, 900, False), (1024, 768, True), (390, 844, True)):
                page = browser.new_page(service_workers="block", has_touch=touch,
                                        viewport={"width": width, "height": height})
                page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(
                    url.split("#")[0]) else route.abort())
                page.set_default_timeout(5000)
                page.goto(url)
                expect(page.locator("#manualMembers input")).to_have_count(24)
                check_navigation(page, "patients")
                check_activity(page)
                if preview and width in (1440, 390):
                    page.screenshot(path=preview / f"sidebar-patients-{width}.png", full_page=width == 390)
                check_strip(page, page, ("#sidebarExpand", "#sidebarCollapse"), "#featureSidebar", ".main-shell",
                            mobile=width <= 780)
                if width == 1440:
                    check_scrolled(page, page.locator("#patientsPage"), page.locator("#sidebarCollapse"),
                                   page.locator("#sidebarExpand"))
                if width == 390:
                    page.locator("#manualOpen").click()
                    page.locator("#identifiers").fill("123?")
                    page.locator('[data-close="manualDialog"]').click()
                    expect(page.locator("#manualDialog")).to_be_hidden()
                    expect(page.locator("#manualLookupHint")).to_contain_text("略過")
                    expect(page.locator("#useTools")).to_be_enabled()
                page.locator("#useTools").click()
                page.locator("#toolStart").click()
                expect(page.locator(".review-handoff-check").first).to_be_visible()
                check_navigation(page, "review")
                current = page.locator(".review-patient-row.is-selected")
                check_current_patient(current)
                other = page.locator(".review-patient-row:not(.is-selected)").first
                other.locator(".review-handoff-check").check()
                expect(page.locator("#reviewSelectionCount")).to_have_text("已選 1 位")
                expect(other).not_to_have_css("background-color", CURRENT_PATIENT)
                expect(current.locator(".review-handoff-check")).not_to_be_checked()
                check_strip(page, page, ("#reviewPatientsToggle",) * 2, "#reviewPatientPanel", "#reviewDetail",
                            mobile=width <= 780)
                expect(other.locator(".review-handoff-check")).to_be_checked()
                if preview:
                    expect(page.locator("#reviewDetail .patient-mrn-copy")).to_be_visible()
                    page.mouse.move(width - 1, 0)
                    page.evaluate("window.scrollTo(0,0)")
                    page.screenshot(path=preview / f"sidebar-review-expanded-{width}.png", full_page=width == 390)
                if preview and width == 1440:
                    page.locator("#reviewPatientsToggle").click()
                    page.locator("#sidebarCollapse").click()
                    page.mouse.move(4, 100)
                    page.screenshot(path=preview / "sidebar-review.png")
                    page.locator("#sidebarExpand").click()
                    page.locator("#reviewPatientsToggle").click()
                if width == 1440:
                    check_cataract_handoff(page)
                page.locator('[data-page="patients"]').click()
                if width == 390:
                    page.locator("#manualOpen").click()
                    dismiss = page.get_by_role("button", name="移除失敗紀錄 123?", exact=True)
                    expect(dismiss.locator("svg.icon")).to_be_visible()
                    dismiss.press("Enter")
                    expect(page.locator("#manualLookupErrors")).to_be_empty()
                    expect(page.locator("#manualMembers input:checked")).to_have_count(24)
                    page.locator('[data-close="manualDialog"]').click()
                page.locator('[data-use-tool="cataract"]').click()
                page.locator("#toolStart").click()
                pane = page.frame_locator("#cataractFrame")
                expect(pane.locator("#cataractPatientsToggle")).to_be_visible()
                check_navigation(page, "cataract")
                check_current_patient(pane.locator('.patient-rail-row:has([aria-current="true"])'))
                mobile = pane.locator("body").evaluate("el=>innerWidth<=780")
                check_strip(page, pane, ("#cataractPatientsToggle",) * 2, "#cataractPatients", ".cataract-main",
                            mobile=mobile)
                if width == 1440:
                    toggle = pane.locator("#cataractPatientsToggle")
                    check_scrolled(page, pane.locator(".cataract-main"), toggle, toggle)
                    if preview:
                        toggle.click()
                        page.mouse.move(300, 0)
                        page.screenshot(path=preview / "sidebar-cataract.png")
                page.close()
            print("PASS: cataract handoff and background append, navigation, task history and patient rails on three screens")
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser-python", default=sys.executable)
    parser.add_argument("--browser", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--preview-dir", type=Path)
    args = parser.parse_args()
    if args.browser:
        return browser_test(args.preview_dir)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from vghks_bot.bot import BotApplication
    from vghks_bot.bot_server import BotServer
    from vghks_bot.selftest_bot import BotSyntheticSDK
    from vghks_bot.settings import Settings

    with tempfile.TemporaryDirectory() as tmp:
        app = BotApplication(Settings(), Path(tmp), BotSyntheticSDK)
        try:
            key = app.login({"username": "TEST", "password": "synthetic", "remember": True})["account"]["id"]
            work = app.workspace(key)
            work.analysis.cataract_queue.delay = lambda *_: 0
            cohort = work.analysis.save_cohort({"source": "manual", "account_id": key,
                "name": "合成術前清單", "mrns": "\n".join(ACTIVITY_MRNS)})
            for target in [{"mrn": mrn} for mrn in ACTIVITY_MRNS] + [{}]:
                state, _, _ = work.analysis.start(
                    {"cohort_id": cohort["id"], "modules": ["cataract"], **target}, enqueue=False)
                state.update(status="completed")
                work.analysis.finish(state)
                work.states.pop(state.data["id"])
            profiles = [{"mrn": f"9990{i:03d}", "name": f"合成病人{i}"} for i in range(1, 25)]
            for member in profiles:
                work.review.db.save("profile", {**member, "id": member["mrn"], "status": "resolved"})
            work.review.db.save("draft", {"id": "current", "manual": profiles})
            with BotServer(0, app) as server:
                worker = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
                worker.start()
                try:
                    cmd = [args.browser_python, "-B", __file__, "--browser"]
                    if args.preview_dir:
                        args.preview_dir.mkdir(parents=True, exist_ok=True)
                        cmd.extend(["--preview-dir", str(args.preview_dir)])
                    subprocess.run(cmd, check=True, input=server.origin + "/#" + app.launch_token,
                                   text=True, timeout=70)
                finally:
                    server.shutdown()
                    worker.join(5)
        finally:
            app.close()


if __name__ == "__main__":
    main()
