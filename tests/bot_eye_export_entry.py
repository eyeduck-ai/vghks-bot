"""Exercise the outpatient shell and the real archive download with synthetic patients only."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from zipfile import ZipFile

FIRST, SECOND = "000001", "000002"


def browser_test(preview):
    from playwright.sync_api import expect, sync_playwright

    origin, token, readonly = json.load(sys.stdin)
    assert urlsplit(origin).hostname == "127.0.0.1"
    errors, calls = [], []
    with sync_playwright() as client:
        browser = client.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1480, "height": 920}, service_workers="block")
        page.set_default_timeout(15000)
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("response", lambda res: errors.append((res.status, urlsplit(res.url).path)) if res.status >= 400 else None)
        page.on("request", lambda req: calls.append(req.post_data_json)
                if req.url.endswith("/tasks/start") else None)
        find = page.frame_locator("#moduleFrame").locator
        entry = page.locator('.workspace-nav-outpatient [data-tool="eyeExport"]')

        def screenshot(name):
            if preview:
                preview.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=preview / ("eye-export-" + name + ".png"))

        def check_zip(mrns):
            with page.expect_download() as saving:
                find("#confirm-download").click()
            download = saving.value
            assert download.suggested_filename.endswith(".zip")
            with ZipFile(download.path()) as output:
                index = json.loads(output.read("manifest.json"))
                assert [p["mrn"] for p in index["patients"]] == mrns
                assert index["options"]["all_surgeries"] is True
                assert index["incomplete_count"] == 0
                for item in index["patients"]:
                    record = json.loads(output.read(item["path"]))
                    assert len(record["visits"]) == 4
                    assert "national_id" not in record["profile"]
            expect(find("#download-status")).to_contain_text("已建立")

        try:
            page.goto(origin + "/#" + token)
            entry.click()
            expect(page.locator("#eyeExportOptions")).to_be_visible()
            if readonly:
                expect(page.locator("#toolStart")).to_have_text("開啟本機資料")
                page.locator("#toolStart").click()
                expect(find("#batch-state")).to_contain_text("已完成")
                expect(find("#r-handoff")).to_be_hidden()
                expect(find("#batch-action")).to_be_hidden()
                find("#download").click()
                check_zip([FIRST, SECOND])
                assert not calls
                assert not errors, errors
                return
            page.locator("#toolIdentifier").evaluate("""(field, value) => {
              const data = new DataTransfer();
              data.setData("text/plain", value);
              field.dispatchEvent(new ClipboardEvent("paste", {clipboardData:data, bubbles:true, cancelable:true}));
            }""", "000099\r\n" + FIRST + "\r\n" + SECOND + "，" + FIRST)
            expect(page.locator("#eyeResumeLookup")).to_be_visible()
            expect(page.locator("#toolIdentifierPending .patient-lookup-state")).to_have_text(["待續查", "待續查"])
            expect(page.locator("#toolStart")).to_be_disabled()
            assert len([v for v in calls if v.get("kind") == "resolve"]) == 1
            page.locator('#toolLookupErrors [aria-label="移除失敗紀錄 000099"]').click()
            page.locator("#eyeResumeLookup").click()
            expect(page.locator("#toolSelectedCount")).to_have_text("2 位病人")
            expect(page.locator("#toolStart")).to_be_enabled()
            page.locator("#eyeOrderFiles").uncheck()
            expect(page.locator("#eyeAllSurgeries")).not_to_be_checked()
            screenshot("source")
            page.locator("#eyeAllSurgeries").check()
            page.locator("#toolStart").click()
            expect(find("#batch-action")).to_have_text("暫停")
            find("#batch-action").click()
            expect(find("#batch-action")).to_have_text("繼續抓取", timeout=15000)
            find("#batch-action").click()
            expect(find("#batch-state")).to_contain_text("已完成", timeout=30000)
            expect(find("#batch-state")).to_contain_text("2 / 2 位")
            expect(find("#breakdown")).to_contain_text("未選取")
            expect(find("#breakdown")).to_contain_text("全科手術")
            expect(find("#breakdown")).to_contain_text("4 次")
            assert [v.get("batch_tool") for v in calls if v.get("kind") == "resolve"] == ["eyeExport"] * 2
            assert [v["order_files"] for v in calls if v.get("kind") == "eye_export"] == [False]
            patient = find('[data-patient-mrn="' + SECOND + '"]')
            patient.click()
            expect(find("#r-facts")).to_contain_text(SECOND)
            check = find('[data-handoff-mrn="' + FIRST + '"]')
            check.check()
            find("#r-search").fill(SECOND)
            expect(check).to_be_hidden()
            expect(find("#r-facts")).to_contain_text(SECOND)
            screenshot("complete")
            find("#download").click()
            expect(find("#download-dialog")).to_be_visible()
            expect(find("#download-dialog #utilityDock")).to_be_hidden()
            expect(find("#scope-info")).to_contain_text("1 位")
            expect(find("#scope-info")).to_contain_text("含全科手術")
            expect(find("#contacts")).not_to_be_checked()
            page.keyboard.press("Escape")
            expect(find("#download-dialog")).to_be_hidden()
            find("#download").click()
            check_zip([FIRST])
            page.set_viewport_size({"width": 430, "height": 810})
            expect(find("#r-patients")).to_be_hidden()
            assert find("body").evaluate("b => b.scrollWidth <= b.clientWidth + 1")
            page.locator("#moduleFrame").scroll_into_view_if_needed()
            screenshot("narrow")
            page.evaluate("scrollTo(0,0)")
            find("#download").click()
            expect(find("#download-dialog #utilityDock")).to_be_hidden()
            assert find("#download-dialog").evaluate("d=>d.scrollWidth <= d.clientWidth+1 && d.offsetWidth <= innerWidth")
            find('input[value="all"]').check()
            expect(find("#scope-info")).to_contain_text("2 位")
            check_zip([FIRST, SECOND])
            find("#r-toggle").click()
            expect(find("#r-patients")).to_be_visible()
            page.set_viewport_size({"width": 1480, "height": 920})
            find("#r-handoff").click()
            page.locator("#handoffModule").select_option("review")
            with page.expect_response("**/tools/handoff") as saved:
                page.locator("#handoffOpen").click()
            assert saved.value.ok and saved.value.request.post_data_json["mrns"] == [FIRST]
            expect(page.locator("#toolWorkspaceLabel")).to_have_text("病歷檢閱")
            entry.click()
            expect(find("#r-search")).to_have_value(SECOND)
            expect(find("#r-facts")).to_contain_text(SECOND)
            find("#r-search").clear()
            expect(check).to_be_checked()
            page.locator('[data-page="tasks"]').click()
            page.locator("#taskQuery").fill(SECOND)
            task = page.locator("#taskList .task-row").filter(has_text="眼科資料打包")
            expect(task).to_have_count(1)
            task.get_by_role("button", name="查看打包").click()
            expect(find("#batch-state")).to_contain_text("已完成")
            expect(find("#r-facts")).to_contain_text(SECOND)
            assert len([v for v in calls if v.get("kind") == "eye_export"]) == 1
            assert not errors, errors
        except Exception:
            screenshot("failed")
            print(errors, file=sys.stderr)
            print(page.locator("body").inner_text()[-900:], file=sys.stderr)
            if page.locator("#moduleFrame").is_visible():
                print(find("body").inner_text(timeout=2000)[:900], file=sys.stderr)
            raise
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser-python", default=sys.executable)
    parser.add_argument("--preview-dir", type=Path)
    parser.add_argument("--browser", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.browser:
        return browser_test(args.preview_dir)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from test_eye_export import EyeSDK
    from vghks_sdk.core.errors import RequestError

    from vghks_bot.bot import BotApplication
    from vghks_bot.bot_server import BotServer
    from vghks_bot.settings import Settings

    def run(tmp, readonly):
        release = threading.Event()
        app = BotApplication(Settings(), Path(tmp), EyeSDK, read_only=readonly)
        try:
            if not readonly:
                key = app.login({"username": "TEST", "password": "synthetic", "remember": True})["account"]["id"]
                work = app.workspace(key)
                stop = work.review.stop
                profile = work.review.profile

                def lookup(mrn, **options):
                    if mrn == "000099":
                        raise RequestError("synthetic throttle", status_code=429, category="HTTP", retry_safe=True)
                    return profile(mrn, **options)

                def pause(task_id):
                    result = stop(task_id)
                    release.set()
                    return result

                work.review.stop = pause
                work.review.profile = lookup
                EyeSDK.on_soap = lambda case: release.wait(20)
            with BotServer(0, app) as server:
                thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
                thread.start()
                try:
                    cmd = [args.browser_python, "-X", "utf8", "-B", __file__, "--browser"]
                    if args.preview_dir:
                        cmd.extend(["--preview-dir", str(args.preview_dir)])
                    subprocess.run(cmd, check=True, input=json.dumps([server.origin, app.launch_token, readonly]),
                                   text=True, timeout=100)
                finally:
                    release.set()
                    server.shutdown()
                    thread.join(5)
        finally:
            EyeSDK.on_soap = None
            app.close()

    with TemporaryDirectory() as tmp:
        run(tmp, False)
        run(tmp, True)
    print("Eye archive shell, pause, ZIP, transfer, narrow and read-only checks passed.")


if __name__ == "__main__":
    main()
