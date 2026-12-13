"""Browser regression for the full-length workspace and patient restore buttons."""
import argparse
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit


def check_strip(page, container, button, panel, next_panel, *, mobile=False):
    from playwright.sync_api import expect

    expand, collapse = container.locator(button[0]), container.locator(button[1])
    rail = container.locator(panel)
    expect(rail).to_be_visible()
    for edge in (0.05, 0.95):
        collapse.click()
        expect(rail).to_be_hidden()
        expect(expand).to_have_attribute("aria-expanded", "false")
        expect(expand).to_be_focused()
        expand.scroll_into_view_if_needed()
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
                check_strip(page, page, ("#sidebarExpand", "#sidebarCollapse"), "#featureSidebar", ".main-shell",
                            mobile=width <= 780)
                if width == 1440:
                    check_scrolled(page, page.locator("#patientsPage"), page.locator("#sidebarCollapse"),
                                   page.locator("#sidebarExpand"))
                page.locator("#useTools").click()
                page.locator("#toolStart").click()
                expect(page.locator(".review-handoff-check").first).to_be_visible()
                check_strip(page, page, ("#reviewPatientsToggle",) * 2, "#reviewPatientPanel", "#reviewDetail",
                            mobile=width <= 780)
                if preview and width == 1440:
                    page.locator("#reviewPatientsToggle").click()
                    page.locator("#sidebarCollapse").click()
                    page.mouse.move(4, 100)
                    page.screenshot(path=preview / "sidebar-review.png")
                    page.locator("#sidebarExpand").click()
                page.locator('[data-page="patients"]').click()
                page.locator('[data-use-tool="cataract"]').click()
                page.locator("#toolStart").click()
                pane = page.frame_locator("#cataractFrame")
                expect(pane.locator("#cataractPatientsToggle")).to_be_visible()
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
            print("PASS: sidebar and patient rails on desktop, tablet and narrow screens")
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
