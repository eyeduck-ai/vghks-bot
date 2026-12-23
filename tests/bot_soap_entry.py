"""Synthetic review via the main shell. Run with --browser-python if Playwright lives elsewhere."""
import argparse
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit


def check_tags(page, touch):
    from playwright.sync_api import expect

    expect(page.locator("#manualMembers input")).to_have_count(1)
    page.locator("#useTools").click()
    page.locator("#toolStart").click()
    record = page.locator("#reviewDetail .soap-record")
    expect(record).to_be_visible(timeout=15000)
    sections = record.locator(".soap-section")
    ap, objective, subjective = (sections.nth(i) for i in range(3))
    expect(ap.locator("mark")).to_have_text(["# FU", "#fu", "#OP", "#APPLY", "#OP", "#", "# OP"])
    expect(objective.locator("mark")).to_have_text(["＃　ivi"])
    expect(subjective.locator("mark")).to_have_count(0)
    badges = page.locator("#reviewDetail .tag-evidence")
    expect(badges.locator(".tag-surgery-time")).to_have_text([
        "CATA OD 2026-09-30 08:00", "VT OS 2026-10-01 09:30", "PPV OD 2026-11-12"])
    assert badges.evaluate_all("""badges=>badges.every(el=>el.scrollWidth<=el.clientWidth+1 &&
        el.getBoundingClientRect().right<=innerWidth)""")
    for label, target in [
        ("# FU", ap.locator("mark").nth(0)),
        ("＃　ivi", objective.locator("mark")),
        ("#APPLY", ap.locator("mark").nth(3)),
        ("PPV OD", ap.locator("mark").nth(6)),
        ("2026-10-01", ap.locator("mark").nth(4)),
        ("2026-09-30", ap.locator("mark").nth(2)),
    ]:
        button = badges.filter(has_text=label)
        if touch:
            button.tap()
        else:
            button.press("Enter")
        expect(target).to_be_focused()
        expect(target).to_have_css("background-color", "rgb(242, 224, 163)")
        expect(target).to_be_in_viewport()
        expect(record.locator(".soap-original[open]")).to_have_count(0)


def browser_test():
    from playwright.sync_api import sync_playwright

    url = sys.stdin.read().strip()
    assert urlsplit(url).hostname == "127.0.0.1"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        try:
            for width, height, touch in ((1440, 900, False), (390, 844, True)):
                page = browser.new_page(service_workers="block", has_touch=touch,
                                        viewport={"width": width, "height": height})
                page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(
                    url.split("#")[0]) else route.abort())
                page.set_default_timeout(6000)
                page.goto(url)
                check_tags(page, touch)
                page.close()
                print("PASS", width, "touch" if touch else "keyboard", "SOAP markers and separate OP jumps")
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser-python", default=sys.executable)
    parser.add_argument("--browser", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.browser:
        return browser_test()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from vghks_sdk import SoapRecord

    from vghks_bot.bot import BotApplication
    from vghks_bot.bot_server import BotServer
    from vghks_bot.selftest_bot import BotSyntheticSDK
    from vghks_bot.settings import Settings

    class EvidenceSDK(BotSyntheticSDK):
        def visits(self, mrn):
            return [case for case in super().visits(mrn) if case.case_no == "ONE"]

        def soap(self, case):
            assert case.patient_mrn == self.context
            s = "🙂 合成主訴\n#OP CATA OD\n#APPLY 試驗"
            o = "合成描述\n＃　ivi 追蹤"
            ap = ("🙂 合成測試\n# FU 3個月\n#fu 6個月\n#OP CATA OD on 20260930 08:00\n#APPLY 試驗\n"
                  + "合成內容\n" * 40 + "#OP VT OS on 20261001 09:30\n# 其他\n# OP PPV OD on 2026-11-12")
            return SoapRecord(case, (s, o, ap), subjective=s, objective=o, assessment_plan=ap,
                              present_sections=("S", "O", "AP"))

    with tempfile.TemporaryDirectory() as tmp:
        app = BotApplication(Settings(), Path(tmp), EvidenceSDK)
        try:
            key = app.login({"username": "TEST", "password": "synthetic", "remember": True})["account"]["id"]
            work = app.workspace(key)
            member = {"mrn": "TEST001", "name": "合成病人一"}
            work.review.db.save("profile", {**member, "id": member["mrn"], "status": "resolved"})
            work.review.db.save("draft", {"id": "current", "manual": [member]})
            with BotServer(0, app) as server:
                worker = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
                worker.start()
                try:
                    subprocess.run([args.browser_python, "-B", __file__, "--browser"], check=True,
                                   input=server.origin + "/#" + app.launch_token, text=True, timeout=70)
                finally:
                    server.shutdown()
                    worker.join(5)
        finally:
            app.close()


if __name__ == "__main__":
    main()
