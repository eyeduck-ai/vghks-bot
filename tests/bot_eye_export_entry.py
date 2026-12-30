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

        def check_zip():
            with page.expect_request("**/eye-export/download") as request, page.expect_download() as saving:
                find("#confirm-download").click()
            payload = request.value.post_data_json
            assert set(payload) == {"cohort_id", "task_id", "contacts", "categories"}
            flags = payload["categories"]
            assert all(flags[key] for key in ("order_oct_files", "order_oct_text", "scans", "approvals"))
            assert not flags["order_fundus_files"] and not flags["order_visual_field_text"]
            assert payload["cohort_id"] and payload["task_id"] and payload["contacts"] is False
            download = saving.value
            assert download.suggested_filename.endswith(".zip")
            with ZipFile(download.path()) as output:
                index = json.loads(output.read("manifest.json"))
                assert [p["mrn"] for p in index["patients"]] == [FIRST, SECOND]
                assert index["patient_count"] == 2
                assert index["options"]["all_surgeries"] is True
                assert index["options"] == dict(flags, contacts=False)
                assert index["incomplete_count"] == 0
                for item in index["patients"]:
                    record = json.loads(output.read(item["path"]))
                    assert len(record["visits"]) == 4
                    assert item["files"] == (1 if item["mrn"] == FIRST else 0)
                    assert "national_id" not in record["profile"]
            expect(find("#download-status")).to_contain_text("已建立整批 2 位")

        def check_batch():
            expect(find("#batch-state")).to_contain_text("已完成", timeout=30000)
            expect(find("#batch-state")).to_contain_text("2 / 2 位")
            expect(find("#batch progress")).to_have_attribute("value", "2")
            expect(find("#ready")).to_have_text("2 位")
            expect(find("#gaps")).to_be_hidden()
            expect(find("#download")).to_have_text("下載整批 ZIP")
            expect(find("#download")).to_be_enabled()
            expect(find("#batch footer")).to_contain_text("匯入")
            expect(find(".patient-rail, [data-patient-mrn], #r-handoff, [data-handoff-mrn]")).to_have_count(0)
            assert not any(mrn in find("main").inner_text() for mrn in (FIRST, SECOND))

        def open_task():
            page.locator('[data-page="tasks"]').click()
            page.locator("#taskQuery").fill(SECOND)
            task = page.locator("#taskList .task-row").filter(has_text="眼科資料打包")
            expect(task).to_have_count(1)
            task.get_by_role("button", name="查看打包").click()
            expect(page.locator("#moduleFrame")).to_be_visible()

        try:
            page.goto(origin + "/#" + token)
            entry.click()
            expect(page.locator("#eyeExportOptions")).to_be_visible()
            if readonly:
                expect(page.locator("#toolStart")).to_have_text("開啟本機資料")
                page.locator("#toolStart").click()
                check_batch()
                expect(find("#batch-action")).to_be_hidden()
                find("#download").click()
                check_zip()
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
            expect(page.locator("#eyeSelectAll")).to_be_checked()
            for selector in ("#eyeGroupOrders", "#eyeRowOct", "#eyeRowFag", "#eyeScans", "#eyeApprovals"):
                expect(page.locator(selector)).to_be_checked()
            screenshot("options")
            page.set_viewport_size({"width": 390, "height": 812})
            assert page.locator("#eyeFileOptions").evaluate("el=>el.scrollWidth <= el.clientWidth + 1")
            page.locator("#eyeGroupOrders").scroll_into_view_if_needed()
            screenshot("options-narrow")
            page.set_viewport_size({"width": 1480, "height": 920})
            page.locator("#eyeSelectAll").uncheck()
            expect(page.locator("#toolStart")).to_be_disabled()
            page.locator("#eyeGroupPatient").check()
            expect(page.locator("#eyeScans")).to_be_checked()
            page.locator("#eyeProfile").uncheck()
            expect(page.locator("#eyeGroupPatient")).to_have_js_property("indeterminate", True)
            page.locator("#eyeRowVisualField").check()
            expect(page.locator("#eyeOrderVisualFieldText")).to_be_checked()
            expect(page.locator("#eyeOrderVisualFieldFiles")).to_be_checked()
            expect(page.locator("#eyeRowOct")).not_to_be_checked()
            expect(page.locator("#eyeGroupOrders")).to_have_js_property("indeterminate", True)
            page.locator("#eyeGroupOrders").check()
            expect(page.locator("#eyeColumnText")).to_be_checked()
            page.locator("#eyeSurgeryFiles").check()
            expect(page.locator("#eyeSurgeries")).to_be_checked()
            page.locator("#eyeSurgeries").uncheck()
            expect(page.locator("#eyeSurgeryFiles")).not_to_be_checked()
            page.locator("#eyeSelectAll").check()
            page.locator("#eyeColumnFiles").uncheck()
            page.locator("#eyeOrderOctFiles").check()
            page.locator("#eyeOrderVisualFieldText").uncheck()
            expect(page.locator("#eyeRowOct")).to_be_checked()
            expect(page.locator("#eyeRowVisualField")).not_to_be_checked()
            expect(page.locator("#eyeRowFag")).to_have_js_property("indeterminate", True)
            expect(page.locator("#eyeAllSurgeries")).not_to_be_checked()
            screenshot("source")
            page.locator("#eyeAllSurgeries").check()
            page.locator("#toolStart").click()
            expect(find("#batch-action")).to_have_text("暫停")
            expect(find("#download")).to_be_disabled()
            screenshot("running")
            find("#batch-action").click()
            expect(find("#batch-action")).to_have_text("繼續抓取", timeout=15000)
            page.locator('[data-page="library"]').click()
            expect(page.locator("#moduleFrame")).to_be_hidden()
            entry.click()
            expect(page.locator("#moduleFrame")).to_be_visible()
            expect(find("#batch-action")).to_have_text("繼續抓取")
            open_task()
            expect(find("#batch-action")).to_have_text("繼續抓取")
            find("#batch-action").click()
            expect(find("#batch-action")).to_have_text("重試缺漏", timeout=30000)
            expect(find("#partial")).to_have_text("1 位")
            expect(find("#gaps li")).to_have_text("手術 PDF · PDF 格式異常（1 項）")
            screenshot("partial")
            find("#download").click()
            expect(find("#scope-info")).to_contain_text("其中 1 位尚未完成或有缺漏")
            page.keyboard.press("Escape")
            find("#batch-action").click()
            check_batch()
            screenshot("complete")
            find("#coverage summary").click()
            expect(find("#breakdown")).to_contain_text("未選取")
            expect(find("#breakdown")).to_contain_text("全科手術")
            expect(find("#breakdown")).to_contain_text("眼底攝影")
            expect(find("#breakdown")).to_contain_text("未選附件")
            expect(find("#breakdown")).to_contain_text("8 次")
            find("#coverage summary").click()
            assert [v.get("batch_tool") for v in calls if v.get("kind") == "resolve"] == ["eyeExport"] * 2
            assert [v["order_fundus_files"] for v in calls if v.get("kind") == "eye_export"] == [False]
            find("#download").click()
            expect(find("#download-dialog")).to_be_visible()
            expect(find("#download-dialog #utilityDock")).to_be_hidden()
            expect(find("#zipOrderFundusFiles")).to_be_hidden()
            expect(find("#zipRowVisualField")).to_be_hidden()
            expect(find("#zipRowOct")).to_be_checked()
            find("#zipColumnText").uncheck()
            expect(find("#zipRowOct")).to_have_js_property("indeterminate", True)
            expect(find("#zipOrderOctFiles")).to_be_checked()
            find("#zipColumnText").check()
            expect(find("#zipOrderVisualFieldText")).not_to_be_checked()
            screenshot("download-options")
            expect(find("#zipAllSurgeries")).to_be_checked()
            expect(find("#scope-info")).to_contain_text("整批 2 位")
            expect(find("#privacy")).to_contain_text("未加密")
            expect(find("#contacts")).not_to_be_checked()
            find("#contacts").check()
            find("#zipSelectAll").uncheck()
            expect(find("#contacts")).not_to_be_checked()
            expect(find("#contacts")).to_be_disabled()
            expect(find("#confirm-download")).to_be_disabled()
            find("#zipNumeric").check()
            with page.expect_download() as subset:
                find("#confirm-download").click()
            with ZipFile(subset.value.path()) as output:
                index = json.loads(output.read("manifest.json"))
                assert [k for k, enabled in index["options"].items() if enabled] == ["numeric"]
                for item in index["patients"]:
                    record = json.loads(output.read(item["path"]))
                    assert item["files"] == 0 and "profile" not in record
                    assert all("numeric" in v and "soap" not in v for v in record["visits"])
            find("#download").click()
            expect(find("#zipSelectAll")).to_be_checked()
            find("#contacts").check()
            page.keyboard.press("Escape")
            expect(find("#download-dialog")).to_be_hidden()
            find("#download").click()
            expect(find("#contacts")).not_to_be_checked()
            check_zip()
            page.set_viewport_size({"width": 430, "height": 810})
            assert find("body").evaluate("b => b.scrollWidth <= b.clientWidth + 1")
            page.locator("#sidebarCollapse").click()
            page.evaluate("scrollTo(0,0)")
            screenshot("narrow")
            find("#download").click()
            expect(find("#download-dialog #utilityDock")).to_be_hidden()
            assert find("#download-dialog").evaluate("d=>d.scrollWidth <= d.clientWidth+1 && d.offsetWidth <= innerWidth")
            expect(find("#download-dialog")).to_have_js_property("scrollTop", 0)
            expect(find("#scope-info")).to_contain_text("整批 2 位")
            screenshot("narrow-download")
            check_zip()
            page.locator("#sidebarExpand").click()
            page.set_viewport_size({"width": 1480, "height": 920})
            open_task()
            check_batch()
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
    from test_eye_export import BODY, EyeSDK
    from vghks_sdk.core.errors import RequestError
    from vghks_sdk.models import BinaryAsset, PatientSurgeryRecord, PdfAttachmentRef

    from vghks_bot.bot import BotApplication
    from vghks_bot.bot_server import BotServer
    from vghks_bot.settings import Settings

    class RetryEyeSDK(EyeSDK):
        invalid_pdf = True

        def surgery_history(self, mrn, options):
            if mrn != FIRST:
                return []
            note = PdfAttachmentRef(mrn, f"//HFS01_1A0/OPG/{mrn}/REQ/note.pdf")
            return [PatientSurgeryRecord(mrn, "2025-01-01", "白內障手術", True, surgery_record_refs=(note,))]

        def surgery_note(self, reference):
            if RetryEyeSDK.invalid_pdf:
                RetryEyeSDK.invalid_pdf = False
                return BinaryAsset(BODY + b"\ntrailing data", "application/pdf")
            return BinaryAsset(BODY, "application/pdf")

    def run(tmp, readonly):
        release = threading.Event()
        app = BotApplication(Settings(), Path(tmp), RetryEyeSDK, read_only=readonly)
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
    print("Eye archive shell, pause, aggregate progress, whole ZIP, narrow and read-only checks passed.")


if __name__ == "__main__":
    main()
